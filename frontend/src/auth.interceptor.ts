import { HttpErrorResponse, HttpInterceptorFn, HttpRequest } from '@angular/common/http';
import { inject } from '@angular/core';
import { catchError, switchMap, throwError } from 'rxjs';
import { AuthService } from './app/features/auth/auth';

// Ajoute le header Authorization à la requête.
function withToken(req: HttpRequest<unknown>, token: string | null): HttpRequest<unknown> {
  return token ? req.clone({ setHeaders: { Authorization: `Bearer ${token}` } }) : req;
}

export const authInterceptor: HttpInterceptorFn = (req, next) => {
  const authService = inject(AuthService);

  // Pas de token hors de l'API, ni sur la requête de refresh elle-même (sinon boucle infinie).
  if (!authService.token() || !req.url.startsWith('/api') || req.url.includes('/token/refresh/')) {
    return next(req);
  }

  // Renouvelle le token AVANT la requête s'il va expirer : plus de 401 dans la console.
  return authService.freshToken().pipe(
    switchMap((token) =>
      next(withToken(req, token)).pipe(
        catchError((error) => {
          // Filet de sécurité : token refusé quand même (horloge du PC décalée, etc.).
          if (error instanceof HttpErrorResponse && error.status === 401) {
            return authService.refreshAccessToken().pipe(
              switchMap((response) => next(withToken(req, response.access))),
            );
          }
          return throwError(() => error);
        }),
      ),
    ),
  );
};