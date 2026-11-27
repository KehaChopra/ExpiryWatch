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
const uploadSection = document.querySelector("#document-upload");
const uploadForm = document.querySelector("#upload-form");
const uploadStatus = document.querySelector("#upload-status");
const documentsUrl = config.apiUrl.replace(/\/+$/, "") + "/documents";
const maxPdfBytes = 5 * 1024 * 1024;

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

async function requestDocuments(accessToken, path = "", method = "GET", data) {
  const request = {
    method,
    headers: { Authorization: `Bearer ${accessToken}` },
  };
  if (data !== undefined) {
    request.headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(data);
  }
  const response = await fetch(documentsUrl + path, request);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    const details = error.message ? " " + error.message : "";
    throw new Error(`Document API returned HTTP ${response.status}.${details}`);
  }
  return response.json();
}

async function downloadPdf(accessToken, documentId, button) {
  button.disabled = true;
  status.textContent = "Preparing download…";
  try {
    const { downloadUrl } = await requestDocuments(
      accessToken, `/${encodeURIComponent(documentId)}/download`
    );
    const link = document.createElement("a");
    link.href = downloadUrl;
    link.rel = "noreferrer";
    link.click();
    status.textContent = "Download requested. Check your browser downloads.";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

function displayDocuments(documents, accessToken) {
  rows.replaceChildren();
  for (const item of documents) {
    const row = rows.insertRow();
    row.insertCell().textContent = item.title;
    row.insertCell().textContent = item.expiryDate;
    const fileCell = row.insertCell();
    if (item.documentId) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Download PDF";
      button.setAttribute("aria-label", `Download ${item.title} PDF`);
      button.addEventListener("click", () => downloadPdf(accessToken, item.documentId, button));
      fileCell.append(button);
    }
  }
  status.textContent = documents.length ? "" : "No documents found.";
  signInButton.hidden = true;
}

async function attachUploadForm(accessToken) {
  let documents = await requestDocuments(accessToken);
  displayDocuments(documents, accessToken);
  uploadSection.hidden = false;

  const uploadButton = uploadForm.querySelector("button");
  let pendingCompletion;

  uploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const fields = new FormData(uploadForm);
    const file = fields.get("file");
    if (!file?.name.toLowerCase().endsWith(".pdf") || file.size < 5 || file.size > maxPdfBytes) {
      uploadStatus.textContent = "Choose a PDF file up to 5 MiB.";
      return;
    }
    const metadata = {
      title: fields.get("title").trim(),
      documentType: fields.get("documentType").trim(),
      ownerEmail: fields.get("ownerEmail").trim(),
      expiryDate: fields.get("expiryDate"),
    };
    const selection = JSON.stringify([metadata, file.name, file.size, file.lastModified]);

    uploadButton.disabled = true;
    uploadStatus.textContent = "Uploading PDF…";
    try {
      if (pendingCompletion?.selection !== selection) {
        const { documentId, upload } = await requestDocuments(accessToken, "", "POST", metadata);
        const s3Form = new FormData();
        for (const [name, value] of Object.entries(upload.fields)) {
          s3Form.append(name, value);
        }
        s3Form.append("file", file);
        const s3Response = await fetch(upload.url, { method: "POST", body: s3Form });
        if (!s3Response.ok) {
          throw new Error(`S3 upload returned HTTP ${s3Response.status}.`);
        }
        pendingCompletion = { selection, documentId };
      }

      const { documentId } = pendingCompletion;
      await requestDocuments(accessToken, `/${encodeURIComponent(documentId)}/complete`, "POST");
      pendingCompletion = undefined;
      documents = [...documents, { documentId, ...metadata }]
        .sort((left, right) => left.expiryDate.localeCompare(right.expiryDate));
      displayDocuments(documents, accessToken);
      uploadForm.reset();
      uploadStatus.textContent = "PDF uploaded and added to the dashboard.";
    } catch (error) {
      uploadStatus.textContent = error.message === "Failed to fetch"
        ? "The browser could not reach AWS. Check API Gateway and S3 CORS settings."
        : error.message;
    } finally {
      uploadButton.disabled = false;
    }
  });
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
  await attachUploadForm(tokens.access_token);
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
