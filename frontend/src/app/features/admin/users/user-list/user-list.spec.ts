import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideTranslateService } from '@ngx-translate/core';
import { CurrentUser } from '@core/services/current-user';
import { ConfirmService } from '@core/services/confirm';
import { ToastService } from '@core/services/toast';
import { AdminUser } from '../../admin-user.model';

import { UserList } from './user-list';

const users: AdminUser[] = [
  { id: 'u1', username: 'alice', email: 'alice@example.test', role: 'USER', avatar: null },
  { id: 'u2', username: 'bob', email: 'bob@example.test', role: 'MODERATOR', avatar: null },
  { id: 'u3', username: 'charlie', email: 'charlie@example.test', role: 'USER', avatar: null },
];

// Vérifie le composant avec ses dépendances (traduction + HTTP simulé)
describe('UserList', () => {
  let component: UserList;
  let fixture: ComponentFixture<UserList>;
  let http: HttpTestingController;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [UserList],
      providers: [provideTranslateService(), provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();

    fixture = TestBed.createComponent(UserList);
    component = fixture.componentInstance;
    http = TestBed.inject(HttpTestingController);
    fixture.detectChanges();
    http.expectOne('/api/users/').flush(users);
    await fixture.whenStable();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it('filtre par nom ou email', () => {
    component.search.set('BOB');
    expect(component.filteredUsers().map((u) => u.username)).toEqual(['bob']);

    component.search.set('charlie@');
    expect(component.filteredUsers().map((u) => u.username)).toEqual(['charlie']);
  });

  it('filtre par rôle', () => {
    component.roleFilter.set('USER');
    expect(component.filteredUsers().map((u) => u.username)).toEqual(['alice', 'charlie']);
  });

  it('coche puis décoche toutes les lignes affichées', () => {
    component.toggleAll();
    expect(component.selected().size).toBe(3);

    component.toggleAll();
    expect(component.selected().size).toBe(0);
  });

  it('supprime les utilisateurs cochés après une seule confirmation', async () => {
    vi.spyOn(TestBed.inject(ConfirmService), 'confirm').mockResolvedValue(true);
    const success = vi.spyOn(TestBed.inject(ToastService), 'success');
    component.toggle('u1');
    component.toggle('u3');
    await component.removeSelected();

    http.expectOne({ method: 'DELETE', url: '/api/users/u1/' }).flush(null);
    http.expectOne({ method: 'DELETE', url: '/api/users/u3/' }).flush(null);

    expect(component.users().map((u) => u.username)).toEqual(['bob']);
    expect(component.selected().size).toBe(0);
    expect(success).toHaveBeenCalledWith('ADMIN.USERS.DELETED_SELECTED', { count: 2 });
  });

  it('modifie le nom et l\'email d\'un utilisateur', () => {
    component.startEdit(users[0]);
    component.editUsername.set('alice2');
    component.saveEdit(users[0]);

    const req = http.expectOne({ method: 'PATCH', url: '/api/users/u1/' });
    expect(req.request.body).toEqual({ username: 'alice2', email: 'alice@example.test' });
    req.flush({ ...users[0], username: 'alice2' });

    expect(component.users()[0].username).toBe('alice2');
    expect(component.editingId()).toBeNull();
  });

  it("n'envoie rien si l'email est invalide", () => {
    component.startEdit(users[0]);
    component.editEmail.set('pas-un-email');
    component.saveEdit(users[0]);

    http.expectNone({ method: 'PATCH', url: '/api/users/u1/' });
    expect(component.canSave()).toBe(false);
  });

  // --- Un admin gère ses propres rôles ---

  // Charge le profil de l'utilisateur connecté avant le premier rendu.
  function loginAs(id: string, role: 'ADMIN' | 'MODERATOR' | 'USER') {
    TestBed.inject(CurrentUser)
      .load()
      .subscribe();
    http.expectOne('/api/users/me/').flush({ id, username: 'me', email: 'me@test', role });
  }

  it("permet à l'admin de changer son propre rôle", () => {
    TestBed.inject(CurrentUser).clear();
    loginAs('u2', 'ADMIN');
    // La liste a déjà été chargée : bob (u2) est l'admin connecté.
    expect(component.myId()).toBe('u2');

    const change = { target: { value: 'MODERATOR' } } as unknown as Event;
    component.changeRole(users[1], change);

    const req = http.expectOne({ method: 'POST', url: '/api/users/u2/promote/' });
    expect(req.request.body).toEqual({ role: 'MODERATOR' });
    req.flush({ ...users[1], role: 'MODERATOR' });

    expect(component.users().find((u) => u.id === 'u2')?.role).toBe('MODERATOR');
  });

  it("ne propose pas de se supprimer soi-même", () => {
    TestBed.inject(CurrentUser).clear();
    loginAs('u2', 'ADMIN');

    expect(component.selectable().map((u) => u.id)).toEqual(['u1', 'u3']);
  });
});

