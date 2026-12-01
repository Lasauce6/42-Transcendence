import { TestBed } from '@angular/core/testing';
import { ConfirmService } from './confirm';

describe('ConfirmService', () => {
  let service: ConfirmService;

  beforeEach(() => {
    TestBed.configureTestingModule({});
    service = TestBed.inject(ConfirmService);
  });

  it('starts closed', () => {
    expect(service.isOpen()).toBe(false);
  });

  it('opens with the request and resolves true on confirm', async () => {
    const promise = service.confirm({ title: 'T', message: 'M', confirmLabel: 'Yes' });

    expect(service.isOpen()).toBe(true);
    expect(service.request()?.title).toBe('T');
    expect(service.request()?.message).toBe('M');
    expect(service.request()?.danger).toBe(false);

    service.accept();
    await expect(promise).resolves.toBe(true);
    expect(service.isOpen()).toBe(false);
  });

  it('resolves false on cancel and closes', async () => {
    const promise = service.confirm({ title: 'T' });

    service.dismiss();
    await expect(promise).resolves.toBe(false);
    expect(service.isOpen()).toBe(false);
  });

  it('marks the request as dangerous when asked', () => {
    service.confirm({ title: 'T', danger: true });

    expect(service.request()?.danger).toBe(true);
    service.dismiss();
  });

  it('defaults the labels when none are given', () => {
    service.confirm({ title: 'T' });

    expect(service.request()?.confirmLabel).toBeNull();
    expect(service.request()?.cancelLabel).toBeNull();
    service.dismiss();
  });

  it('a second confirm replaces the first one and resolves it as cancelled', async () => {
    const first = service.confirm({ title: 'first' });
    const second = service.confirm({ title: 'second' });

    await expect(first).resolves.toBe(false);
    expect(service.request()?.title).toBe('second');

    service.accept();
    await expect(second).resolves.toBe(true);
  });
});
