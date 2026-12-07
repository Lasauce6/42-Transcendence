import { HttpClient } from '@angular/common/http';
import { DOCUMENT, inject, Injectable, signal } from '@angular/core';
import { catchError, finalize, map, Observable, of, shareReplay, tap, throwError } from 'rxjs';
import { environment } from '../../../environments/environment';
import { CurrentUser } from '@core/services/current-user';

export type OAuthProvider = 'google' | 'github' | 'fortytwo';

@Injectable({
  providedIn: 'root',
})
export class AuthService {
  http = inject(HttpClient);
  private readonly document = inject(DOCUMENT);
  private readonly _isLoggedIn = signal<boolean>(false);
  readonly isLoggedIn = this._isLoggedIn.asReadonly();
  private readonly _token = signal<string | null>(null);
  private readonly _refreshToken = signal<string | null>(null);
  readonly token = this._token.asReadonly();
  private readonly currentUser = inject(CurrentUser);
  private readonly _tempToken = signal<string | null>(null);
  readonly tempToken = this._tempToken.asReadonly();

  private readonly storage = this.document.defaultView?.localStorage;

  constructor() {
    const access = this.storage?.getItem('auth_access');
    const refresh = this.storage?.getItem('auth_refresh');

    if (access && refresh) {
      // Restaure les signals avant le passage des guards.
      this._token.set(access);
      this._refreshToken.set(refresh);
      this._isLoggedIn.set(true);

      queueMicrotask(() => {
        this.currentUser.load().subscribe({
          error: (error) => {
            if (error.status === 401) {
              this.logout();
            }
          },
        });
      });
    }

    // Un autre onglet a modifié les tokens (login, refresh ou logout).
    this.document.defaultView?.addEventListener('storage', (event) => {
      if (event.storageArea !== this.storage) return;
      if (event.key !== null && event.key !== 'auth_access' && event.key !== 'auth_refresh') return;
      this.syncFromStorage();
    });
  }
  private syncFromStorage() {
    const access = this.storage?.getItem('auth_access');
    const refresh = this.storage?.getItem('auth_refresh');

    if (access && refresh) {
      const wasLoggedIn = this._isLoggedIn();
      this._token.set(access);
      this._refreshToken.set(refresh);
      this._isLoggedIn.set(true);
      if (!wasLoggedIn) {
        this.currentUser.load().subscribe();
      }
      return;
    }

    if (this._isLoggedIn()) {
      // Déconnexion faite dans un autre onglet
      this.logout();
      this.document.defaultView?.location.assign('/login');
    }
  }

  login(credentials: LoginModel) {
    return this.http
      .post<LoginResponse>(`${environment.apiUrl}/users/auth/login/`, credentials)
      .pipe(
        tap((response) => {
          this._tempToken.set(null);

          if (response.two_fa_pending) {
            // Ne conserve pas une ancienne session pendant le challenge.
            this.logout();
            this._tempToken.set(response.access);
            return;
          }

          this.setTokens(response.access, response.refresh);
        }),
      );
  }

  loginWithProvider(provider: OAuthProvider): void {
    const backendProvider = provider === 'fortytwo' ? '42' : provider;
    const url = `${environment.apiUrl}/auth/oauth/${backendProvider}/login/`;

    if (this.readCsrfToken()) {
      this.submitOAuthForm(url);
      return;
    }
    this.http.get(url, { responseType: 'text' }).subscribe({
      next: () => this.submitOAuthForm(url),
      error: (err) => console.error('OAuth: cookie CSRF introuvable', err),
    });
  }

  private readCsrfToken(): string | null {
    const match = this.document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : null;
  }

  private submitOAuthForm(url: string): void {
    const token = this.readCsrfToken();
    if (!token) return;

    const form = this.document.createElement('form');
    form.method = 'POST';
    form.action = url;

    const input = this.document.createElement('input');
    input.type = 'hidden';
    input.name = 'csrfmiddlewaretoken';
    input.value = token;

    form.appendChild(input);
    this.document.body.appendChild(form);
    form.submit();
  }

  setTokens(access: string, refresh: string) {
    this.storage?.setItem('auth_access', access);
    this.storage?.setItem('auth_refresh', refresh);

    this._token.set(access);
    this._refreshToken.set(refresh);
    this._tempToken.set(null);
    this._isLoggedIn.set(true);

    this.currentUser.load().subscribe();
  }

  register(payload: RegisterPayload) {
    return this.http.post(`${environment.apiUrl}/register/`, payload);
  }

  refreshAccessToken() {
    return this.http
      .post<{
        access: string;
        refresh?: string;
      }>(`${environment.apiUrl}/token/refresh/`, { refresh: this._refreshToken() })
      .pipe(
        tap((response) => {
          this._token.set(response.access);
          this.storage?.setItem('auth_access', response.access);

          // Conserve le nouveau refresh si le backend le renouvelle.
          if (response.refresh) {
            this._refreshToken.set(response.refresh);
            this.storage?.setItem('auth_refresh', response.refresh);
          }
        }),
        // Refresh refusé (refresh token expiré) : la session est finie.
        catchError((error) => {
          this.logout();
          return throwError(() => error);
        }),
      );
  }

  private refreshInFlight: Observable<string> | null = null;

  // Renvoie un token valide : le renouvelle AVANT l'appel s'il expire dans moins de 30 s.
  freshToken(): Observable<string | null> {
    const token = this._token();
    if (!token || !this.isExpiringSoon(token)) {
      return of(token);
    }
    // Si plusieurs requêtes partent en même temps, elles partagent un seul refresh.
    if (!this.refreshInFlight) {
      this.refreshInFlight = this.refreshAccessToken().pipe(
        map((response) => response.access),
        finalize(() => (this.refreshInFlight = null)),
        shareReplay(1),
      );
    }
    return this.refreshInFlight;
  }

  // Lit la date d'expiration (exp) écrite dans le token.
  private isExpiringSoon(token: string): boolean {
    try {
      const payload = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
      const { exp } = JSON.parse(atob(payload));
      return exp * 1000 - Date.now() < 30_000;
    } catch {
      return true;
    }
  }

  completeTwoFactorLogin(access: string, refresh: string) {
    this.setTokens(access, refresh);
  }

  signOut(): Observable<unknown> {
    if (!this._token()) {
      this.logout();
      return of(null);
    }
    return this.http.post(`${environment.apiUrl}/logout/`, {}).pipe(
      catchError(() => of(null)),
      finalize(() => this.logout()),
    );
  }

  logout() {
    this.storage?.removeItem('auth_access');
    this.storage?.removeItem('auth_refresh');

    this._token.set(null);
    this._refreshToken.set(null);
    this._tempToken.set(null);
    this._isLoggedIn.set(false);
    this.currentUser.clear();
  }
}

export interface LoginModel {
  username: string;
  password: string;
}

export interface RegisterFormModel {
  username: string;
  email: string;
  password: string;
  confirmPassword: string;
}

export interface RegisterPayload {
  username: string;
  email: string;
  password: string;
}

export interface LoginResponse {
  access: string;
  refresh: string;
  two_fa_pending: boolean;
}
