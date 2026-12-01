import { Component, ElementRef, HostListener, effect, inject, viewChild } from '@angular/core';
import { TranslatePipe } from '@ngx-translate/core';
import { ConfirmService } from '@core/services/confirm';
import { UiButton } from './button';
import { UiIcon } from './icon';

// Modale de confirmation du design system, pilotée par ConfirmService.
// Remplace window.confirm : même contrat (une question, deux réponses), mais
// dans le style de l'appli et accessible (dialog modal, focus initial sur
// l'option sûre, Echap pour annuler).
@Component({
  selector: 'ui-confirm-dialog',
  imports: [TranslatePipe, UiButton, UiIcon],
  template: `
    @if (request(); as r) {
      <div
        data-confirm-backdrop
        class="fixed inset-0 z-[1100] flex items-center justify-center bg-bg/70 p-4 backdrop-blur-sm"
        (click)="cancel()"
      >
        <div
          role="dialog"
          aria-modal="true"
          [attr.aria-labelledby]="'confirm-title-' + id"
          [attr.aria-describedby]="r.message ? 'confirm-message-' + id : null"
          class="flex w-full max-w-md flex-col gap-4 rounded-card border border-line-strong bg-surface p-6 shadow-[0_16px_48px_rgb(0_0_0/0.45)]"
          (click)="$event.stopPropagation()"
        >
          <h2 [id]="'confirm-title-' + id" class="text-lg [text-wrap:balance]">{{ r.title }}</h2>
          @if (r.message) {
            <p [id]="'confirm-message-' + id" class="text-sm text-muted">{{ r.message }}</p>
          }
          <div class="flex flex-wrap justify-end gap-3">
            <button #cancelButton uiButton variant="secondary" type="button" (click)="cancel()">
              <ui-icon name="x" [size]="16" />{{ r.cancelLabel || ('CONFIRM.CANCEL' | translate) }}
            </button>
            <button uiButton [variant]="r.danger ? 'danger' : 'primary'" type="button" (click)="ok()">
              <ui-icon [name]="r.danger ? 'trash' : 'check'" [size]="16" />{{ r.confirmLabel || ('CONFIRM.OK' | translate) }}
            </button>
          </div>
        </div>
      </div>
    }
  `,
})
export class UiConfirmDialog {
  private readonly service = inject(ConfirmService);
  readonly request = this.service.request;
  // Id statique par instance : suffit à relier titre et message au dialog.
  readonly id = Math.random().toString(36).slice(2, 8);

  // Le bouton porte l'attribut uiButton, sélecteur du composant UiButton : la
  // référence de template pointe donc sur l'instance du composant. On lit
  // explicitement l'ElementRef pour pouvoir poser le focus sur le nœud DOM.
  private readonly cancelButton = viewChild<UiButton, ElementRef<HTMLButtonElement>>('cancelButton', {
    read: ElementRef,
  });

  constructor() {
    // Le bouton n'existe qu'une fois la modale rendue. L'effet lit à la fois
    // request() et cancelButton() : il se relance donc quand le bouton apparaît,
    // et pose le focus à ce moment-là (pas au montage du composant).
    effect(() => {
      if (this.request()) {
        this.cancelButton()?.nativeElement.focus();
      }
    });
  }

  // Le focus va à l'option sûre : une action destructive ne doit jamais être
  // déclenchée par une simple pression sur Entrée à l'ouverture.
  @HostListener('document:keydown.escape')
  onEscape(): void {
    if (this.service.isOpen()) {
      this.service.dismiss();
    }
  }

  ok(): void {
    this.service.accept();
  }

  cancel(): void {
    this.service.dismiss();
  }
}
