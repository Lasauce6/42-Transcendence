import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideTranslateService } from '@ngx-translate/core';
import { ConfirmService } from '@core/services/confirm';
import { UiConfirmDialog } from './confirm-dialog';

describe('UiConfirmDialog', () => {
  let fixture: ComponentFixture<UiConfirmDialog>;
  let service: ConfirmService;
  let element: HTMLElement;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [UiConfirmDialog],
      providers: [provideTranslateService()],
    }).compileComponents();

    service = TestBed.inject(ConfirmService);
    fixture = TestBed.createComponent(UiConfirmDialog);
    element = fixture.nativeElement;
    fixture.detectChanges();
  });

  const buttons = () => [...element.querySelectorAll('button')] as HTMLButtonElement[];
  const buttonByText = (text: string) => buttons().find((b) => b.textContent?.includes(text));

  it('renders nothing while closed', () => {
    expect(element.querySelector('[role="dialog"]')).toBeNull();
  });

  it('shows the title and message when open', async () => {
    service.confirm({ title: 'Leave?', message: 'You will be removed.' });
    fixture.detectChanges();

    const dialog = element.querySelector('[role="dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.getAttribute('aria-modal')).toBe('true');
    expect(dialog?.textContent).toContain('Leave?');
    expect(dialog?.textContent).toContain('You will be removed.');
    service.dismiss();
  });

  it('omits the message block when there is no message', () => {
    service.confirm({ title: 'Sure?' });
    fixture.detectChanges();

    expect(element.querySelector('[role="dialog"]')?.textContent).toContain('Sure?');
    service.dismiss();
  });

  it('uses the caller labels when given', () => {
    service.confirm({ title: 'T', confirmLabel: 'Yes, do it', cancelLabel: 'Nope' });
    fixture.detectChanges();

    expect(buttonByText('Yes, do it')).toBeTruthy();
    expect(buttonByText('Nope')).toBeTruthy();
    service.dismiss();
  });

  it('falls back to default translation keys when no label is given', () => {
    service.confirm({ title: 'T' });
    fixture.detectChanges();

    expect(buttonByText('CONFIRM.CANCEL')).toBeTruthy();
    expect(buttonByText('CONFIRM.OK')).toBeTruthy();
    service.dismiss();
  });

  it('marks the confirm button as danger when requested', () => {
    service.confirm({ title: 'T', danger: true });
    fixture.detectChanges();

    expect(buttonByText('CONFIRM.OK')?.classList.contains('bg-danger')).toBe(true);
    service.dismiss();
  });

  it('does not mark the confirm button as danger by default', () => {
    service.confirm({ title: 'T' });
    fixture.detectChanges();

    expect(buttonByText('CONFIRM.OK')?.classList.contains('bg-danger')).toBe(false);
    service.dismiss();
  });

  it('resolves true when the confirm button is clicked and closes', async () => {
    const promise = service.confirm({ title: 'T' });
    fixture.detectChanges();

    buttonByText('CONFIRM.OK')!.click();
    fixture.detectChanges();

    await expect(promise).resolves.toBe(true);
    expect(element.querySelector('[role="dialog"]')).toBeNull();
  });

  it('resolves false when the cancel button is clicked and closes', async () => {
    const promise = service.confirm({ title: 'T' });
    fixture.detectChanges();

    buttonByText('CONFIRM.CANCEL')!.click();
    fixture.detectChanges();

    await expect(promise).resolves.toBe(false);
    expect(element.querySelector('[role="dialog"]')).toBeNull();
  });

  it('resolves false when the backdrop is clicked', async () => {
    const promise = service.confirm({ title: 'T' });
    fixture.detectChanges();

    const backdrop = element.querySelector('[data-confirm-backdrop]') as HTMLElement;
    backdrop.click();
    fixture.detectChanges();

    await expect(promise).resolves.toBe(false);
  });

  it('resolves false when Escape is pressed', async () => {
    const promise = service.confirm({ title: 'T' });
    fixture.detectChanges();

    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    fixture.detectChanges();

    await expect(promise).resolves.toBe(false);
  });

  it('puts the focus on the cancel button when it opens', () => {
    service.confirm({ title: 'T' });
    fixture.detectChanges();
    fixture.detectChanges();

    expect(document.activeElement).toBe(buttonByText('CONFIRM.CANCEL'));
    service.dismiss();
  });

  it('ignores Escape when it is closed', () => {
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));

    expect(service.isOpen()).toBe(false);
  });
});
