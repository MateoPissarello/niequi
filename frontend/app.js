(function () {
  "use strict";

  const cfg = window.NEQUI_CONFIG || {};
  const API_BASE = cfg.apiBaseUrl || "";
  const COGNITO_REGION = cfg.cognitoRegion || "us-east-1";
  const COGNITO_CLIENT_ID = cfg.cognitoClientId || "";
  const COGNITO_ENDPOINT = `https://cognito-idp.${COGNITO_REGION}.amazonaws.com/`;

  const SESSION_KEY = "nequi_session_v1";

  const state = {
    token: null,
    email: null,
    wallet: null,
    balanceHidden: false,
    lastIdemKey: null,
    activeOp: "transfer",
  };

  // ==================== DOM REFERENCES ====================
  const authView = document.getElementById("auth-view");
  const walletView = document.getElementById("wallet-view");
  const authFeedback = document.getElementById("auth-feedback");
  const opFeedback = document.getElementById("op-feedback");

  const loginForm = document.getElementById("login-form");
  const registerForm = document.getElementById("register-form");
  const confirmForm = document.getElementById("confirm-form");

  const userEmailLabel = document.getElementById("user-email-label");
  const balanceValue = document.getElementById("balance-value");
  const walletIdValue = document.getElementById("wallet-id-value");
  const walletEmptyState = document.getElementById("wallet-empty-state");
  const walletGrid = document.getElementById("wallet-grid");

  const opTitle = document.getElementById("op-title");
  const opSubtitle = document.getElementById("op-subtitle");
  const transferForm = document.getElementById("transfer-form");
  const cashInForm = document.getElementById("cash-in-form");
  const cashOutForm = document.getElementById("cash-out-form");

  const reuseIdemCheckbox = document.getElementById("reuse-idem-checkbox");
  const lastIdemKeyEl = document.getElementById("last-idem-key");
  const lastCorrIdEl = document.getElementById("last-corr-id");

  const txEmpty = document.getElementById("tx-empty");
  const txList = document.getElementById("tx-list");

  // ==================== FORMATTERS ====================
  const copFormatter = new Intl.NumberFormat("es-CO", {
    maximumFractionDigits: 0,
  });

  function formatCop(amount) {
    return `$ ${copFormatter.format(Number(amount) || 0)}`;
  }

  function formatDate(iso) {
    try {
      return new Intl.DateTimeFormat("es-CO", {
        day: "2-digit",
        month: "short",
        hour: "2-digit",
        minute: "2-digit",
      }).format(new Date(iso));
    } catch {
      return iso;
    }
  }

  function generateUuid() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return `idem-${Date.now()}-${Math.random().toString(16).slice(2, 10)}`;
  }

  function showFeedback(el, message, type) {
    el.textContent = message;
    el.className = `feedback feedback--${type}`;
    el.hidden = false;
  }

  function clearFeedback(el) {
    el.hidden = true;
    el.textContent = "";
  }

  // ==================== COGNITO PUBLIC API ====================
  async function cognitoCall(target, payload) {
    if (!COGNITO_CLIENT_ID) {
      throw new Error("Cognito Client ID no configurado. Verifica config.js del despliegue.");
    }
    const resp = await fetch(COGNITO_ENDPOINT, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-amz-json-1.1",
        "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}`,
      },
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.message || data.__type || "Error autenticando con Cognito.");
    }
    return data;
  }

  // ==================== BACKEND API ====================
  async function apiRequest(path, options = {}) {
    const headers = {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    };
    if (state.token) {
      headers.Authorization = `Bearer ${state.token}`;
    }

    const resp = await fetch(`${API_BASE}${path}`, {
      method: options.method || "GET",
      headers,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });

    const corrId = resp.headers.get("X-Correlation-Id");
    if (corrId) {
      lastCorrIdEl.textContent = corrId;
    }

    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const err = new Error(data.detail || `Error HTTP ${resp.status}`);
      err.status = resp.status;
      err.correlationId = corrId;
      throw err;
    }
    return data;
  }

  function getNextIdempotencyKey() {
    if (reuseIdemCheckbox.checked && state.lastIdemKey) {
      return state.lastIdemKey;
    }
    const key = generateUuid();
    state.lastIdemKey = key;
    lastIdemKeyEl.textContent = key;
    return key;
  }

  // ==================== RENDERING ====================
  function renderBalance() {
    if (!state.wallet) {
      balanceValue.textContent = "$ 0";
      walletIdValue.textContent = "—";
      return;
    }
    balanceValue.textContent = state.balanceHidden
      ? "$ •••••••"
      : formatCop(state.wallet.balance_cop);
    walletIdValue.textContent = state.wallet.wallet_id;
  }

  const TX_LABELS = {
    CASH_IN: "Recarga recibida",
    CASH_OUT: "Retiro realizado",
    TRANSFER_OUT: "Envío realizado",
    TRANSFER_IN: "Plata recibida",
  };

  function renderTransactions(transactions) {
    txList.innerHTML = "";
    if (!transactions || transactions.length === 0) {
      txEmpty.hidden = false;
      return;
    }
    txEmpty.hidden = true;

    for (const tx of transactions) {
      const li = document.createElement("li");
      li.className = "tx-item";

      const left = document.createElement("div");
      left.className = "tx-left";

      const title = document.createElement("div");
      title.className = "tx-title";
      title.textContent = TX_LABELS[tx.type] || tx.type;

      if (tx.status === "REJECTED_FRAUD") {
        const badge = document.createElement("span");
        badge.className = "tx-badge-fraud";
        badge.textContent = `Bloqueada · ${tx.reason_code || "FRAUDE"}`;
        title.appendChild(badge);
      }

      const sub = document.createElement("div");
      sub.className = "tx-sub";
      const parts = [formatDate(tx.created_at)];
      if (tx.counterparty_wallet_id) {
        parts.push(tx.counterparty_wallet_id);
      }
      sub.textContent = parts.join(" · ");

      left.appendChild(title);
      left.appendChild(sub);

      const right = document.createElement("div");
      right.className = "tx-right";
      const amountEl = document.createElement("span");
      const isCredit = tx.type === "CASH_IN" || tx.type === "TRANSFER_IN";
      if (tx.status === "REJECTED_FRAUD") {
        amountEl.className = "tx-amount tx-amount--fraud";
        amountEl.textContent = formatCop(tx.amount_cop);
      } else {
        amountEl.className = `tx-amount ${isCredit ? "tx-amount--in" : "tx-amount--out"}`;
        amountEl.textContent = `${isCredit ? "+" : "-"} ${formatCop(tx.amount_cop)}`;
      }
      right.appendChild(amountEl);

      li.appendChild(left);
      li.appendChild(right);
      txList.appendChild(li);
    }
  }

  async function loadWalletData() {
    try {
      const wallet = await apiRequest("/api/wallets/me");
      state.wallet = wallet;
      walletEmptyState.hidden = true;
      walletGrid.hidden = false;
      renderBalance();

      const history = await apiRequest("/api/wallets/me/transactions?limit=30");
      renderTransactions(history.transactions);
    } catch (err) {
      if (err.status === 404) {
        state.wallet = null;
        walletEmptyState.hidden = false;
        walletGrid.hidden = true;
        renderBalance();
      } else if (err.status === 401) {
        logout("Tu sesión expiró. Ingresa nuevamente.");
      } else {
        showFeedback(opFeedback, err.message, "error");
      }
    }
  }

  function enterWalletView() {
    authView.hidden = true;
    walletView.hidden = false;
    userEmailLabel.textContent = state.email || "";
    clearFeedback(opFeedback);
    loadWalletData();
  }

  function logout(notice) {
    state.token = null;
    state.email = null;
    state.wallet = null;
    sessionStorage.removeItem(SESSION_KEY);
    walletView.hidden = true;
    authView.hidden = false;
    if (notice) {
      showFeedback(authFeedback, notice, "error");
    } else {
      clearFeedback(authFeedback);
    }
  }

  // ==================== AUTH TABS & HANDLERS ====================
  function switchAuthTab(tabName) {
    document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
      const active = btn.dataset.authTab === tabName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    loginForm.hidden = tabName !== "login";
    registerForm.hidden = tabName !== "register";
    confirmForm.hidden = tabName !== "confirm";
    clearFeedback(authFeedback);
  }

  document.querySelectorAll("[data-auth-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchAuthTab(btn.dataset.authTab));
  });

  loginForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(authFeedback);
    const email = document.getElementById("login-email").value.trim();
    const password = document.getElementById("login-password").value;
    try {
      let data = await cognitoCall("InitiateAuth", {
        AuthFlow: "USER_PASSWORD_AUTH",
        ClientId: COGNITO_CLIENT_ID,
        AuthParameters: { USERNAME: email, PASSWORD: password },
      });
      if (data.ChallengeName === "NEW_PASSWORD_REQUIRED") {
        data = await cognitoCall("RespondToAuthChallenge", {
          ClientId: COGNITO_CLIENT_ID,
          ChallengeName: "NEW_PASSWORD_REQUIRED",
          Session: data.Session,
          ChallengeResponses: {
            USERNAME: email,
            NEW_PASSWORD: password,
          },
        });
      }
      const idToken = data.AuthenticationResult && data.AuthenticationResult.IdToken;
      if (!idToken) {
        throw new Error("No se recibió el token de sesión desde Cognito.");
      }
      state.token = idToken;
      state.email = email;
      sessionStorage.setItem(SESSION_KEY, JSON.stringify({ token: idToken, email }));
      enterWalletView();
    } catch (err) {
      showFeedback(authFeedback, err.message, "error");
    }
  });

  registerForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(authFeedback);
    const email = document.getElementById("register-email").value.trim();
    const password = document.getElementById("register-password").value;
    try {
      await cognitoCall("SignUp", {
        ClientId: COGNITO_CLIENT_ID,
        Username: email,
        Password: password,
        UserAttributes: [{ Name: "email", Value: email }],
      });
      document.getElementById("confirm-email").value = email;
      switchAuthTab("confirm");
      showFeedback(
        authFeedback,
        "Cuenta creada. Revisa tu correo e ingresa el código de verificación.",
        "success"
      );
    } catch (err) {
      showFeedback(authFeedback, err.message, "error");
    }
  });

  confirmForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(authFeedback);
    const email = document.getElementById("confirm-email").value.trim();
    const code = document.getElementById("confirm-code").value.trim();
    try {
      await cognitoCall("ConfirmSignUp", {
        ClientId: COGNITO_CLIENT_ID,
        Username: email,
        ConfirmationCode: code,
      });
      document.getElementById("login-email").value = email;
      switchAuthTab("login");
      showFeedback(authFeedback, "Cuenta confirmada. Ya puedes iniciar sesión.", "success");
    } catch (err) {
      showFeedback(authFeedback, err.message, "error");
    }
  });

  // ==================== WALLET INTERACTIONS ====================
  const OP_META = {
    transfer: {
      title: "Enviar plata",
      subtitle: "Transferencia atómica inmediata a otra cuenta Ñequi.",
    },
    "cash-in": {
      title: "Recargar cuenta",
      subtitle: "Acredita fondos en COP mediante pasarela simulada.",
    },
    "cash-out": {
      title: "Retirar plata",
      subtitle: "Retira fondos disponibles con validación de saldo y antifraude.",
    },
  };

  function switchOpTab(opName) {
    state.activeOp = opName;
    document.querySelectorAll("[data-op-tab]").forEach((btn) => {
      const active = btn.dataset.opTab === opName;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });
    opTitle.textContent = OP_META[opName].title;
    opSubtitle.textContent = OP_META[opName].subtitle;
    transferForm.hidden = opName !== "transfer";
    cashInForm.hidden = opName !== "cash-in";
    cashOutForm.hidden = opName !== "cash-out";
    clearFeedback(opFeedback);
  }

  document.querySelectorAll("[data-op-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchOpTab(btn.dataset.opTab));
  });

  document.getElementById("toggle-balance-btn").addEventListener("click", () => {
    state.balanceHidden = !state.balanceHidden;
    renderBalance();
  });

  document.getElementById("copy-wallet-btn").addEventListener("click", async () => {
    if (!state.wallet) return;
    try {
      await navigator.clipboard.writeText(state.wallet.wallet_id);
      const btn = document.getElementById("copy-wallet-btn");
      btn.textContent = "Copiado";
      setTimeout(() => {
        btn.textContent = "Copiar";
      }, 1500);
    } catch {
      // Clipboard API unavailable in non-secure local context
    }
  });

  document.getElementById("logout-btn").addEventListener("click", () => logout());
  document.getElementById("refresh-btn").addEventListener("click", () => loadWalletData());

  document.getElementById("create-wallet-btn").addEventListener("click", async () => {
    try {
      await apiRequest("/api/wallets", { method: "POST" });
      await loadWalletData();
      showFeedback(opFeedback, "Billetera Ñequi activada correctamente.", "success");
    } catch (err) {
      showFeedback(opFeedback, err.message, "error");
    }
  });

  transferForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(opFeedback);
    const dest = document.getElementById("transfer-dest").value.trim().toUpperCase();
    const amount = Number.parseInt(document.getElementById("transfer-amount").value, 10);
    const desc = document.getElementById("transfer-desc").value.trim() || "Transferencia Nequi";
    const idemKey = getNextIdempotencyKey();
    try {
      const tx = await apiRequest("/api/wallets/me/transfers", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        body: { destination_wallet_id: dest, amount_cop: amount, description: desc },
      });
      showFeedback(
        opFeedback,
        `Envío completado (${formatCop(tx.amount_cop)}) · Ref: ${tx.transaction_id}`,
        "success"
      );
      await loadWalletData();
    } catch (err) {
      showFeedback(opFeedback, err.message, "error");
      await loadWalletData();
    }
  });

  cashInForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(opFeedback);
    const amount = Number.parseInt(document.getElementById("cash-in-amount").value, 10);
    const ref = document.getElementById("cash-in-ref").value.trim();
    const idemKey = getNextIdempotencyKey();
    try {
      const tx = await apiRequest("/api/wallets/me/cash-in", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        body: { amount_cop: amount, payment_reference: ref },
      });
      showFeedback(
        opFeedback,
        `Recarga acreditada (${formatCop(tx.amount_cop)}) · Ref: ${tx.transaction_id}`,
        "success"
      );
      await loadWalletData();
    } catch (err) {
      showFeedback(opFeedback, err.message, "error");
      await loadWalletData();
    }
  });

  cashOutForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFeedback(opFeedback);
    const amount = Number.parseInt(document.getElementById("cash-out-amount").value, 10);
    const dest = document.getElementById("cash-out-dest").value.trim();
    const idemKey = getNextIdempotencyKey();
    try {
      const tx = await apiRequest("/api/wallets/me/cash-out", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        body: { amount_cop: amount, destination_account: dest },
      });
      showFeedback(
        opFeedback,
        `Retiro completado (${formatCop(tx.amount_cop)}) · Ref: ${tx.transaction_id}`,
        "success"
      );
      await loadWalletData();
    } catch (err) {
      showFeedback(opFeedback, err.message, "error");
      await loadWalletData();
    }
  });

  // ==================== BOOT ====================
  const saved = sessionStorage.getItem(SESSION_KEY);
  if (saved) {
    try {
      const parsed = JSON.parse(saved);
      if (parsed.token) {
        state.token = parsed.token;
        state.email = parsed.email || "";
        enterWalletView();
      }
    } catch {
      sessionStorage.removeItem(SESSION_KEY);
    }
  }
})();
