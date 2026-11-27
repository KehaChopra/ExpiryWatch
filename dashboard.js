"use strict";

// Use HTTPS for both AWS URLs. Copy the Cognito domain from Branding > Domain.
const config = {
  cognitoDomain: "https://ap-southeast-2ijrcxreym.auth.ap-southeast-2.amazoncognito.com",
  clientId: "22sj73j10depjdhqpt2d2dc35p",
  apiUrl: "https://pqjexy4j66.execute-api.ap-southeast-2.amazonaws.com",
  redirectUri: "http://localhost:8000/",
};

const pendingLoginKey = "expirywatch.pendingLogin";
const title = document.querySelector("h1");
const rows = document.querySelector("table tbody");
const signInButton = document.createElement("button");
const status = document.createElement("p");

signInButton.type = "button";
signInButton.textContent = "Sign in";
status.setAttribute("role", "status");
title.after(signInButton, status);
rows.replaceChildren();

function base64Url(bytes) {
  return btoa(String.fromCharCode(...bytes))
    .replaceAll("+", "-")
    .replaceAll("/", "_")
    .replace(/=+$/, "");
}

function randomValue() {
  return base64Url(crypto.getRandomValues(new Uint8Array(32)));
}

async function startSignIn() {
  const verifier = randomValue();
  const state = randomValue();
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  sessionStorage.setItem(pendingLoginKey, JSON.stringify({ verifier, state }));

  const authorizeUrl = new URL("/oauth2/authorize", config.cognitoDomain);
  authorizeUrl.search = new URLSearchParams({
    response_type: "code",
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    scope: "openid",
    state,
    code_challenge: base64Url(new Uint8Array(digest)),
    code_challenge_method: "S256",
  });
  window.location.assign(authorizeUrl);
}

async function loadDocuments(accessToken) {
  const apiUrl = config.apiUrl.replace(/\/+$/, "") + "/documents";
  const response = await fetch(apiUrl, {
    headers: { Authorization: `Bearer ${accessToken}` },
  });
  if (!response.ok) {
    throw new Error(`Document API returned HTTP ${response.status}.`);
  }

  const documents = await response.json();
  for (const document of documents) {
    const row = rows.insertRow();
    row.insertCell().textContent = document.title;
    row.insertCell().textContent = document.expiryDate;
  }
  status.textContent = documents.length ? "" : "No documents found.";
  signInButton.hidden = true;
}

async function finishSignIn(parameters) {
  const pending = JSON.parse(sessionStorage.getItem(pendingLoginKey) ?? "null");
  sessionStorage.removeItem(pendingLoginKey);
  history.replaceState(null, "", window.location.pathname);
  if (!pending || parameters.get("state") !== pending.state || !parameters.has("code")) {
    throw new Error("Sign-in could not be completed. Start again using this page's Sign in button.");
  }

  const response = await fetch(new URL("/oauth2/token", config.cognitoDomain), {
    method: "POST",
    body: new URLSearchParams({
      grant_type: "authorization_code",
      client_id: config.clientId,
      redirect_uri: config.redirectUri,
      code: parameters.get("code"),
      code_verifier: pending.verifier,
    }),
  });
  if (!response.ok) {
    throw new Error(`Cognito token exchange returned HTTP ${response.status}. Sign in again.`);
  }
  const tokens = await response.json();
  if (!tokens.access_token) {
    throw new Error("Cognito did not return an access token.");
  }
  await loadDocuments(tokens.access_token);
}

function showError(error) {
  signInButton.disabled = false;
  status.textContent = error.message === "Failed to fetch"
    ? "The browser could not reach Cognito or the API. Check the URLs and the API CORS settings."
    : error.message;
}

function startDashboard() {
  if ([config.cognitoDomain, config.clientId, config.apiUrl].some(
    (value) => !value.trim() || value.startsWith("YOUR_")
  )) {
    signInButton.disabled = true;
    status.textContent = "Set the Cognito domain, client ID, and API URL in dashboard.js.";
    return;
  }

  signInButton.addEventListener("click", () => {
    signInButton.disabled = true;
    startSignIn().catch(showError);
  });

  const parameters = new URLSearchParams(location.search);
  if (parameters.has("code") || parameters.has("error")) {
    signInButton.disabled = true;
    status.textContent = "Loading documents…";
    finishSignIn(parameters).catch(showError);
  } else {
    status.textContent = "Sign in to load your documents.";
  }
}

startDashboard();
