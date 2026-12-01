import { Injectable, signal } from '@angular/core';

// Ce que la modale doit afficher. Les labels sont null quand l'appelant n'en
// a pas donné : la modale utilise alors ses traductions par défaut.
export interface ConfirmRequest {
  title: string;
  message?: string;
  confirmLabel?: string | null;
  cancelLabel?: string | null;
  // Teinte le bouton de confirmation en rouge pour les actions destructrices.
  danger?: boolean;
}

// Remplace window.confirm par une modale dans le design system. Même principe
// que ToastService : un service racine, un seul composant rendu dans app.html.
@Injectable({ providedIn: 'root' })
export class ConfirmService {
  private readonly _request = signal<ConfirmRequest | null>(null);
  readonly request = this._request.asReadonly();
  readonly isOpen = () => this._request() !== null;

  private resolver: ((confirmed: boolean) => void) | null = null;

  // Ouvre la modale et renvoie vrai si l'utilisateur confirme, faux sinon.
  confirm(request: ConfirmRequest): Promise<boolean> {
    // Une modale à la fois : la précédente est annulée plutôt que laissée en suspens.
    if (this.resolver) {
      this.resolver(false);
    }
    return new Promise<boolean>((resolve) => {
      this.resolver = resolve;
      this._request.set({
        ...request,
        message: request.message ?? undefined,
        confirmLabel: request.confirmLabel ?? null,
        cancelLabel: request.cancelLabel ?? null,
        danger: request.danger ?? false,
      });
    });
  }

  accept(): void {
    this.settle(true);
  }

  dismiss(): void {
    this.settle(false);
  }

  private settle(result: boolean): void {
    const resolve = this.resolver;
    this.resolver = null;
    this._request.set(null);
    resolve?.(result);
  }
}
