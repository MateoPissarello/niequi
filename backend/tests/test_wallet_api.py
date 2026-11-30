import uuid


def _auth(token: str, idem_key: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {token}"}
    if idem_key is not None:
        headers["Idempotency-Key"] = idem_key
    return headers


def test_health_and_security_headers(client):
    resp = client.get("/api/health", headers={"X-Correlation-Id": "corr-test-123"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.headers["X-Correlation-Id"] == "corr-test-123"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Cache-Control"] == "no-store"


def test_authn_and_authz_anti_bola(client, make_jwt):
    # Missing auth -> 401
    assert client.get("/api/wallets/me").status_code == 401

    # Invalid JWT -> 401
    assert client.get("/api/wallets/me", headers=_auth("not-a-jwt")).status_code == 401

    token_a = make_jwt(sub="user-alice")
    token_b = make_jwt(sub="user-bob")

    # Alice creates her wallet
    w_a = client.post("/api/wallets", headers=_auth(token_a))
    assert w_a.status_code == 201
    wallet_a_id = w_a.json()["wallet_id"]
    assert w_a.json()["balance_cop"] == 0

    # Alice can read her own wallet by ID
    assert client.get(f"/api/wallets/{wallet_a_id}", headers=_auth(token_a)).status_code == 200

    # Bob tries to access Alice's wallet (BOLA/IDOR) -> 403 Forbidden
    bola_resp = client.get(f"/api/wallets/{wallet_a_id}", headers=_auth(token_b))
    assert bola_resp.status_code == 403

    # Mass assignment (unknown extra field) -> 422
    mass_resp = client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token_a, str(uuid.uuid4())),
        json={"amount_cop": 50_000, "balance_cop": 9_999_999},
    )
    assert mass_resp.status_code == 422


def test_full_wallet_lifecycle_and_never_negative(client, make_jwt):
    token_a = make_jwt(sub="user-alice")
    token_b = make_jwt(sub="user-bob")

    w_a = client.post("/api/wallets", headers=_auth(token_a)).json()
    w_b = client.post("/api/wallets", headers=_auth(token_b)).json()

    # Cash-in 1,000,000 COP to Alice
    ci = client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token_a, str(uuid.uuid4())),
        json={"amount_cop": 1_000_000},
    )
    assert ci.status_code == 201
    assert ci.json()["balance_after_cop"] == 1_000_000

    # Atomic transfer 400,000 COP from Alice -> Bob
    tr = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_a, str(uuid.uuid4())),
        json={"destination_wallet_id": w_b["wallet_id"], "amount_cop": 400_000},
    )
    assert tr.status_code == 201
    assert tr.json()["status"] == "COMPLETED"
    assert tr.json()["balance_after_cop"] == 600_000

    # Verify both balances updated atomically
    assert client.get("/api/wallets/me", headers=_auth(token_a)).json()["balance_cop"] == 600_000
    assert client.get("/api/wallets/me", headers=_auth(token_b)).json()["balance_cop"] == 400_000

    # Cash-out 150,000 COP from Bob
    co = client.post(
        "/api/wallets/me/cash-out",
        headers=_auth(token_b, str(uuid.uuid4())),
        json={"amount_cop": 150_000},
    )
    assert co.status_code == 201
    assert co.json()["balance_after_cop"] == 250_000

    # Never negative balance: cash-out > balance -> 400
    over_co = client.post(
        "/api/wallets/me/cash-out",
        headers=_auth(token_b, str(uuid.uuid4())),
        json={"amount_cop": 500_000},
    )
    assert over_co.status_code == 400
    assert client.get("/api/wallets/me", headers=_auth(token_b)).json()["balance_cop"] == 250_000

    # Never negative balance: transfer > balance (even above fraud cap) -> 400 before fraud
    over_tr = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_b, str(uuid.uuid4())),
        json={"destination_wallet_id": w_a["wallet_id"], "amount_cop": 3_000_000},
    )
    assert over_tr.status_code == 400
    assert "Insufficient funds" in over_tr.json()["detail"]
    assert client.get("/api/wallets/me", headers=_auth(token_b)).json()["balance_cop"] == 250_000

    # Transfer to non-existent destination wallet -> 404 and rollback
    bad_dest = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_b, str(uuid.uuid4())),
        json={"destination_wallet_id": "NEQ-DOESNOTEXIST", "amount_cop": 50_000},
    )
    assert bad_dest.status_code == 404
    assert client.get("/api/wallets/me", headers=_auth(token_b)).json()["balance_cop"] == 250_000

    # Transaction history
    hist_a = client.get("/api/wallets/me/transactions", headers=_auth(token_a)).json()
    assert len(hist_a["transactions"]) == 2
    assert hist_a["transactions"][0]["type"] == "TRANSFER_OUT"
    assert hist_a["transactions"][1]["type"] == "CASH_IN"


def test_idempotency_replay_and_conflict(client, make_jwt):
    token_a = make_jwt(sub="user-idem-a")
    token_b = make_jwt(sub="user-idem-b")

    client.post("/api/wallets", headers=_auth(token_a))
    w_b = client.post("/api/wallets", headers=_auth(token_b)).json()

    # Missing Idempotency-Key -> 400
    missing = client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token_a),
        json={"amount_cop": 500_000},
    )
    assert missing.status_code == 400

    # Fund Alice
    client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token_a, str(uuid.uuid4())),
        json={"amount_cop": 500_000},
    )

    # First transfer with idem_key
    idem_key = str(uuid.uuid4())
    r1 = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_a, idem_key),
        json={"destination_wallet_id": w_b["wallet_id"], "amount_cop": 100_000},
    )
    assert r1.status_code == 201

    # Retry with same idem_key & same payload -> returns original response, no double debit
    r2 = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_a, idem_key),
        json={"destination_wallet_id": w_b["wallet_id"], "amount_cop": 100_000},
    )
    assert r2.status_code == 201
    assert r2.json()["transaction_id"] == r1.json()["transaction_id"]
    assert client.get("/api/wallets/me", headers=_auth(token_a)).json()["balance_cop"] == 400_000
    assert client.get("/api/wallets/me", headers=_auth(token_b)).json()["balance_cop"] == 100_000

    # Reusing same idem_key with different payload -> 409 Conflict
    r3 = client.post(
        "/api/wallets/me/transfers",
        headers=_auth(token_a, idem_key),
        json={"destination_wallet_id": w_b["wallet_id"], "amount_cop": 200_000},
    )
    assert r3.status_code == 409


def test_fraud_rule_1_max_tx_amount(client, make_jwt):
    token = make_jwt(sub="user-fraud-1")
    client.post("/api/wallets", headers=_auth(token))

    # Default limit is 2,000,000 COP -> 2,500,000 COP must be rejected with 403
    resp = client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token, str(uuid.uuid4())),
        json={"amount_cop": 2_500_000},
    )
    assert resp.status_code == 403
    assert "RULE_MAX_TX_AMOUNT" in resp.json()["detail"] or "limit" in resp.json()["detail"]

    # Verify REJECTED_FRAUD was recorded in history for traceability
    hist = client.get("/api/wallets/me/transactions", headers=_auth(token)).json()
    assert len(hist["transactions"]) == 1
    assert hist["transactions"][0]["status"] == "REJECTED_FRAUD"
    assert hist["transactions"][0]["reason_code"] == "RULE_MAX_TX_AMOUNT"


def test_fraud_rule_2_window_cumulative_limit(client, make_jwt, monkeypatch):
    # Raise velocity limit so we isolate Rule 2 (window cumulative 5,000,000 COP)
    monkeypatch.setenv("VELOCITY_MAX_OPS", "20")
    from app.config import get_settings

    get_settings.cache_clear()

    token = make_jwt(sub="user-fraud-2")
    client.post("/api/wallets", headers=_auth(token))

    # Fund 6,000,000 COP in 3 legal cash-ins of 2,000,000 COP each
    for _ in range(3):
        r = client.post(
            "/api/wallets/me/cash-in",
            headers=_auth(token, str(uuid.uuid4())),
            json={"amount_cop": 2_000_000},
        )
        assert r.status_code == 201

    # 2 cash-outs of 2,000,000 COP = 4,000,000 COP (allowed)
    for _ in range(2):
        r = client.post(
            "/api/wallets/me/cash-out",
            headers=_auth(token, str(uuid.uuid4())),
            json={"amount_cop": 2_000_000},
        )
        assert r.status_code == 201

    # 3rd cash-out of 1,500,000 COP -> cumulative 5,500,000 > 5,000,000 -> 403
    blocked = client.post(
        "/api/wallets/me/cash-out",
        headers=_auth(token, str(uuid.uuid4())),
        json={"amount_cop": 1_500_000},
    )
    assert blocked.status_code == 403
    hist = client.get("/api/wallets/me/transactions", headers=_auth(token)).json()
    assert hist["transactions"][0]["status"] == "REJECTED_FRAUD"
    assert hist["transactions"][0]["reason_code"] == "RULE_WINDOW_AMOUNT_LIMIT"


def test_fraud_rule_3_velocity_anomaly(client, make_jwt):
    token = make_jwt(sub="user-fraud-3")
    client.post("/api/wallets", headers=_auth(token))

    # Default velocity limit: 5 operations in 60s
    for _ in range(5):
        r = client.post(
            "/api/wallets/me/cash-in",
            headers=_auth(token, str(uuid.uuid4())),
            json={"amount_cop": 10_000},
        )
        assert r.status_code == 201

    # 6th operation in <60s -> 429 Too Many Requests + REJECTED_FRAUD
    blocked = client.post(
        "/api/wallets/me/cash-in",
        headers=_auth(token, str(uuid.uuid4())),
        json={"amount_cop": 10_000},
    )
    assert blocked.status_code == 429
    hist = client.get("/api/wallets/me/transactions", headers=_auth(token)).json()
    assert hist["transactions"][0]["status"] == "REJECTED_FRAUD"
    assert hist["transactions"][0]["reason_code"] == "RULE_VELOCITY_ANOMALY"


def test_debug_error_requires_auth_and_dev_env(client, make_jwt, monkeypatch):
    # Unauthenticated request must be rejected with 401
    assert client.post("/api/debug/error").status_code == 401

    # Authenticated request in non-dev env must return 404
    token = make_jwt(sub="user-debug")
    monkeypatch.setenv("ENVIRONMENT", "prod")
    from app.config import get_settings

    get_settings.cache_clear()
    assert client.post("/api/debug/error", headers=_auth(token)).status_code == 404

    # Authenticated request in dev env returns 500 for observability verification
    monkeypatch.setenv("ENVIRONMENT", "dev")
    get_settings.cache_clear()
    resp = client.post("/api/debug/error", headers=_auth(token))
    assert resp.status_code == 500
    assert "X-Correlation-Id" in resp.headers
