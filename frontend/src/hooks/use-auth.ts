"use client";

import { useCallback, useEffect } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { useAuthStore } from "@/stores";
import { apiClient, ApiError } from "@/lib/api-client";
import type { User, LoginRequest, RegisterRequest } from "@/types";
import { ROUTES } from "@/lib/constants";
import { isAppAdmin } from "@/lib/utils";

// Session-level singletons so /auth/me runs ONCE per page load no matter how
// many components mount useAuth(). Concurrent mounts share the in-flight
// promise; later mounts skip entirely (the store is persisted across the
// session). Reset on logout so the next login re-checks.
let authCheckPromise: Promise<void> | null = null;
let authChecked = false;

// Access tokens expire after 15 min. The in-memory token (used by the chat
// WebSocket and proxied API calls) is set once on load and would otherwise go
// stale while the tab stays open — causing WS auth failures / "Offline" chat.
// Refresh it ahead of expiry on a single shared interval. /auth/me
// transparently mints a fresh access token from the refresh cookie.
let tokenRefreshTimer: ReturnType<typeof setInterval> | null = null;
const TOKEN_REFRESH_INTERVAL_MS = 10 * 60 * 1000;

// Transient backend failures (restart, 5xx, network blip) must not be treated as
// "not logged in": doing so empties the in-memory access token forever and the
// chat socket — which only opens once a token exists — never reconnects.
let authRetryTimer: ReturnType<typeof setTimeout> | null = null;
let authRetryAttempts = 0;
const AUTH_RETRY_MAX_ATTEMPTS = 6;

function scheduleAuthRetry(setUser: (u: User | null) => void): void {
  if (authRetryTimer) return; // a retry is already queued — don't stack more
  if (authRetryAttempts >= AUTH_RETRY_MAX_ATTEMPTS) return;
  const delay = Math.min(2000 * 2 ** authRetryAttempts, 15000);
  authRetryAttempts += 1;
  authRetryTimer = setTimeout(() => {
    authRetryTimer = null;
    void runAuthCheck(setUser);
  }, delay);
}

function resetAuthRetry(): void {
  if (authRetryTimer) {
    clearTimeout(authRetryTimer);
    authRetryTimer = null;
  }
  authRetryAttempts = 0;
}

function ensureTokenRefresh(): void {
  if (tokenRefreshTimer) return;
  tokenRefreshTimer = setInterval(() => {
    if (!useAuthStore.getState().isAuthenticated) return;
    void (async () => {
      try {
        const data = await apiClient.get<User & { access_token?: string }>("/auth/me");
        if (data.access_token) useAuthStore.getState().setAccessToken(data.access_token);
      } catch {
        // Ignore — the next real request (or its 401 → refresh) handles failure.
      }
    })();
  }, TOKEN_REFRESH_INTERVAL_MS);
}

function stopTokenRefresh(): void {
  if (tokenRefreshTimer) {
    clearInterval(tokenRefreshTimer);
    tokenRefreshTimer = null;
  }
}

function runAuthCheck(setUser: (u: User | null) => void): Promise<void> {
  if (authChecked) return Promise.resolve();
  if (authCheckPromise) return authCheckPromise;
  authCheckPromise = (async () => {
    try {
      const data = await apiClient.get<User & { access_token?: string }>("/auth/me");
      const { access_token, ...userData } = data;
      setUser(userData as User);
      useAuthStore.getState().setAccessToken(access_token ?? null);
      authChecked = true;
      resetAuthRetry();
    } catch (error) {
      // 401/403 means the backend really says "you are not signed in".
      const definitive =
        error instanceof ApiError && (error.status === 401 || error.status === 403);
      if (definitive) {
        setUser(null);
        useAuthStore.getState().setAccessToken(null);
        authChecked = true;
      } else {
        // Backend temporarily unavailable: keep the session, retry with backoff.
        // Leaving `authChecked` false lets the next mount (or the retry) re-check.
        scheduleAuthRetry(setUser);
      }
    } finally {
      authCheckPromise = null;
    }
  })();
  return authCheckPromise;
}

export function useAuth() {
  const router = useRouter();
  const { user, isAuthenticated, isLoading, setUser, setLoading, logout } = useAuthStore();

  // Check auth status once per session. /auth/me returns the access_token in
  // the body (httpOnly cookie isn't JS-readable) for WebSocket auth.
  useEffect(() => {
    void runAuthCheck(setUser);
    ensureTokenRefresh();
  }, [setUser]);

  const login = useCallback(
    async (credentials: LoginRequest) => {
      setLoading(true);
      try {
        const response = await apiClient.post<{
          user: User;
          access_token: string;
          message: string;
        }>("/auth/login", credentials);
        setUser(response.user);
        useAuthStore.getState().setAccessToken(response.access_token);
        authChecked = true; // login already populated user + token; skip /auth/me
        router.push(isAppAdmin(response.user) ? ROUTES.DASHBOARD : ROUTES.CHAT);
        return response;
      } finally {
        setLoading(false);
      }
    },
    [router, setUser, setLoading],
  );

  const register = useCallback(async (data: RegisterRequest) => {
    const response = await apiClient.post<{ id: string; email: string }>("/auth/register", data);
    return response;
  }, []);

  const handleLogout = useCallback(async () => {
    try {
      await apiClient.post("/auth/logout");
    } catch {
      // Ignore logout errors
    } finally {
      authChecked = false; // re-check on next login
      authCheckPromise = null;
      resetAuthRetry();
      stopTokenRefresh();
      logout();
      toast.success("Logged out");
      router.push(ROUTES.LOGIN);
    }
  }, [logout, router]);

  const refreshToken = useCallback(async () => {
    try {
      const refreshResponse = await apiClient.post<{ access_token: string; message: string }>(
        "/auth/refresh",
      );
      useAuthStore.getState().setAccessToken(refreshResponse.access_token);
      const userData = await apiClient.get<User>("/auth/me");
      setUser(userData);
      return true;
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        logout();
        router.push(ROUTES.LOGIN);
      }
      return false;
    }
  }, [logout, router, setUser]);

  return {
    user,
    isAuthenticated,
    isLoading,
    login,
    register,
    logout: handleLogout,
    refreshToken,
  };
}
