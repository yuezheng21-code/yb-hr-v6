/**
 * Auth service — thin wrappers around the V7 auth endpoints.
 * Token and user are retained only in memory. The browser restores sessions
 * through the HttpOnly server cookie, which JavaScript cannot read.
 */
import { api, resetSessionGuard } from './api.js';
import { claimOfflineCopy, dropOfflineCopy } from './offlineCopy.js';

let sessionToken = null;
let sessionUser = null;

/** Retrieve the stored token, or null. */
export function getToken() {
  return sessionToken;
}

/** Retrieve the stored user object, or null. */
export function getUser() {
  return sessionUser;
}

/** Persist token + user. */
export function persistSession(token, user) {
  resetSessionGuard();
  // another account than the one the offline copy was filled for: it goes before this session reads anything
  claimOfflineCopy(user);
  sessionToken = token;
  sessionUser = user;
}

/** Clear current session data. */
export function clearSession() {
  sessionToken = null;
  sessionUser = null;
  localStorage.removeItem('hr7_token');
  localStorage.removeItem('hr7_user');
  // Also clear legacy V6 keys
  localStorage.removeItem('hr6_token');
  localStorage.removeItem('hr6_user');
}

/** Username/password login. Returns { token, user }. */
export async function loginWithPassword(username, password) {
  const data = await api('/api/v1/auth/login', { method: 'POST', body: { username, password } });
  // V7 returns { access_token, token_type, user } — normalise to { token, user }
  return { token: data.access_token, user: data.user };
}

/** Request a password reset link for an associated email address. */
export async function requestPasswordReset(email) {
  return api('/api/v1/auth/password-reset/request', { method: 'POST', body: { email } });
}

/** Confirm a password reset using the one-time email token. */
export async function confirmPasswordReset(token, newPassword) {
  return api('/api/v1/auth/password-reset/confirm', { method: 'POST', body: { token, new_password: newPassword } });
}

/** Logout — best-effort server call; always clears the in-memory session. */
export async function logout(token) {
  try {
    await api('/api/v1/auth/logout', { method: 'POST', token });
  } catch {
    // ignore errors
  } finally {
    clearSession();
    // the offline copy of API answers belongs to this person: a shared phone or the site tablet
    // must not show it to the next one who signs in
    await dropOfflineCopy();
  }
}
