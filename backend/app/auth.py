import json
from dataclasses import dataclass
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError

from app.config import Settings, get_settings
from app.logging_utils import log_event

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class AuthenticatedUser:
    sub: str
    email: str | None = None


def _load_jwks_keys(jwks_json: str) -> dict[str, object]:
    if not jwks_json:
        return {}
    data = json.loads(jwks_json)
    keys: dict[str, object] = {}
    for key_dict in data.get("keys", []):
        kid = key_dict.get("kid")
        if kid:
            keys[kid] = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(key_dict))
    return keys


def verify_cognito_token(token: str, settings: Settings) -> AuthenticatedUser:
    try:
        header = jwt.get_unverified_header(token)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid JWT header",
        ) from exc

    if header.get("alg") != "RS256":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unsupported JWT algorithm",
        )

    kid = header.get("kid")
    jwks_keys = _load_jwks_keys(settings.cognito_jwks_json)
    public_key = jwks_keys.get(kid) if kid else None
    if public_key is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown signing key",
        )

    decode_kwargs: dict[str, object] = {
        "algorithms": ["RS256"],
        "options": {"verify_aud": False},
    }
    if settings.cognito_issuer:
        decode_kwargs["issuer"] = settings.cognito_issuer

    try:
        claims = jwt.decode(token, key=public_key, **decode_kwargs)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token verification failed",
        ) from exc

    claim_use = claims.get("token_use")
    if settings.cognito_client_id:
        if claim_use == "id" and claims.get("aud") != settings.cognito_client_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token audience",
            )
        if claim_use == "access" and claims.get("client_id") != settings.cognito_client_id:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token client_id",
            )

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing subject",
        )

    email = claims.get("email") if isinstance(claims.get("email"), str) else None
    return AuthenticatedUser(sub=sub, email=email)


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUser:
    if credentials is None or not credentials.credentials:
        log_event("auth_missing_credentials", status_code=401)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return verify_cognito_token(credentials.credentials, settings)


CurrentUserDep = Annotated[AuthenticatedUser, Depends(get_current_user)]
