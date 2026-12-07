import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { signal } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter, Router } from '@angular/router';
import { provideTranslateService } from '@ngx-translate/core';
import { Subject } from 'rxjs';
import { ChannelMember, ChatMessage, MemberEvent } from '@core/models/chat.model';
import { ChatSocket } from '@core/services/chat-socket';
import { ConfirmRequest, ConfirmService } from '@core/services/confirm';
import { CurrentUser } from '@core/services/current-user';
import { ToastService } from '@core/services/toast';
import { environment } from '@env/environment';
import { ChatWindow, MAX_FILE_SIZE } from './chat-window';

// Faux socket : mêmes fonctions que le vrai, mais sans connexion réseau.
const fakeSocket = {
  messages: signal<ChatMessage[]>([]),
  connected: signal(false),
  open: vi.fn(),
  setHistory: () => {},
  send: () => true,
  close: vi.fn(),
  markDeleted: vi.fn(),
  memberEvents: new Subject<MemberEvent>(),
  unavailable: new Subject<void>(),
};

// Fausse modale de confirmation : acceptNext() / cancelNext() décident de la
// prochaine réponse, et chaque demande est gardée pour être inspectée.
// `pending` laisse la modale ouverte sans répondre, pour vérifier qu'une
// action attend vraiment la décision de l'utilisateur.
const confirmDialog = {
  requests: [] as ConfirmRequest[],
  nextAnswer: true,
  pending: false,
  acceptNext() {
    this.nextAnswer = true;
  },
  cancelNext() {
    this.nextAnswer = false;
  },
  service: {
    confirm: (request: ConfirmRequest) => {
      confirmDialog.requests.push(request);
      if (confirmDialog.pending) {
        return new Promise<boolean>(() => {});
      }
      return Promise.resolve(confirmDialog.nextAnswer);
    },
  } as unknown as ConfirmService,
};

describe('ChatWindow', () => {
  let component: ChatWindow;
  let fixture: ComponentFixture<ChatWindow>;
  let http: HttpTestingController;

  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [ChatWindow],
      providers: [
        provideHttpClient(),
        provideHttpClientTesting(),
        provideRouter([]),
        provideTranslateService(),
        { provide: ConfirmService, useValue: confirmDialog.service },
      ],
    })
      .overrideComponent(ChatWindow, {
        set: { providers: [{ provide: ChatSocket, useValue: fakeSocket }] },
      })
      .compileComponents();

    fixture = TestBed.createComponent(ChatWindow);
    component = fixture.componentInstance;
    http = TestBed.inject(HttpTestingController);
    confirmDialog.requests.length = 0;
    confirmDialog.nextAnswer = true;
    confirmDialog.pending = false;
    await fixture.whenStable();
  });

  it('should create', () => {
    expect(component).toBeTruthy();
  });

  it("n'ouvre pas une conversation qui n'existe plus", () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    fakeSocket.open.mockClear();

    http.expectOne('/api/channels/').flush([]);

    http.expectNone((r) => r.url.endsWith('/messages/'));
    expect(fakeSocket.open).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(['/chat']);
  });

  it('revient à la liste quand la conversation est supprimée', () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);

    fakeSocket.unavailable.next();

    expect(navigate).toHaveBeenCalledWith(['/chat']);
  });

  it("vide le champ après l'envoi d'un message", () => {
    component.draft.set('salut');
    component.send();

    expect(component.draft()).toBe('');
  });

  // Fabrique l'événement envoyé par le champ fichier quand on choisit un fichier.
  function fileEvent(): Event {
    const file = new File(['contenu'], 'photo.png', { type: 'image/png' });
    return { target: { files: [file], value: 'photo.png' } } as unknown as Event;
  }

  it('envoie le fichier choisi après confirmation, puis vide le champ texte', async () => {
    component.draft.set('regarde');
    component.onFileSelected(fileEvent());
    await fixture.whenStable();
    // La confirmation est demandée avant l'envoi : la modale a été appelée.
    expect(confirmDialog.requests[0].title).toBe('CHAT.CONFIRM_SEND_FILE');

    const req = http.expectOne((req) => req.url.endsWith('/attachments/'));
    expect(component.uploading()).toBe(true);
    req.flush({});

    expect(component.uploading()).toBe(false);
    expect(component.uploadError()).toBe(false);
    expect(component.draft()).toBe('');
  });

  it("n'envoie pas le fichier si l'utilisateur annule la modale", async () => {
    confirmDialog.cancelNext();
    component.onFileSelected(fileEvent());
    await fixture.whenStable();

    http.expectNone((req) => req.url.endsWith('/attachments/'));
    expect(component.uploading()).toBe(false);
    expect(component.uploadError()).toBe(false);
  });

  it("n'envoie rien tant que la modale est ouverte", () => {
    // Modale laissée en suspens : tant que l'utilisateur n'a pas répondu, rien ne part.
    confirmDialog.pending = true;
    component.onFileSelected(fileEvent());

    http.expectNone((req) => req.url.endsWith('/attachments/'));
    expect(component.uploading()).toBe(false);
    expect(confirmDialog.requests).toHaveLength(1);
    confirmDialog.pending = false;
  });

  it("affiche une erreur si l'envoi du fichier échoue", async () => {
    component.onFileSelected(fileEvent());
    await fixture.whenStable();

    http
      .expectOne((req) => req.url.endsWith('/attachments/'))
      .flush({}, { status: 400, statusText: 'Bad Request' });

    expect(component.uploading()).toBe(false);
    expect(component.uploadError()).toBe(true);
  });

  it("n'envoie rien si aucun fichier n'est choisi", () => {
    component.onFileSelected({ target: { files: [] } } as unknown as Event);

    http.expectNone((req) => req.url.endsWith('/attachments/'));
    expect(component.uploading()).toBe(false);
  });

  it('ajoute un membre puis vide le champ', () => {
    component.memberName.set('alice');
    component.addMember();

    http.expectOne('/api/users/').flush([{ id: 'u2', username: 'alice' }]);
    http.expectOne((req) => req.url.endsWith('/add-member/')).flush({});

    expect(component.memberAdded()).toBe(true);
    expect(component.memberName()).toBe('');
  });

  it('affiche une erreur si la personne à ajouter est introuvable', () => {
    component.memberName.set('inconnu');
    component.addMember();

    http.expectOne('/api/users/').flush([]);

    expect(component.memberError()).toBe(true);
    expect(component.memberAdded()).toBe(false);
  });

  // Fabrique l'événement du champ fichier pour un fichier donné.
  function eventFor(file: File): Event {
    return { target: { files: [file], value: file.name } } as unknown as Event;
  }

  it("refuse un format de fichier non accepté sans l'envoyer ni demander confirmation", async () => {
    component.onFileSelected(eventFor(new File(['x'], 'script.exe')));
    await fixture.whenStable();

    http.expectNone((req) => req.url.endsWith('/attachments/'));
    expect(component.fileError()).toBe('CHAT.FILE_BAD_TYPE');
    expect(component.uploading()).toBe(false);
    // Un fichier refusé ne doit pas faire perdre de temps avec une modale.
    expect(confirmDialog.requests).toHaveLength(0);
  });

  it("refuse un fichier trop lourd sans l'envoyer ni demander confirmation", async () => {
    const big = new File(['x'], 'gros.pdf');
    Object.defineProperty(big, 'size', { value: MAX_FILE_SIZE + 1 });
    component.onFileSelected(eventFor(big));
    await fixture.whenStable();

    http.expectNone((req) => req.url.endsWith('/attachments/'));
    expect(component.fileError()).toBe('CHAT.FILE_TOO_BIG');
    expect(confirmDialog.requests).toHaveLength(0);
  });

  it("demande la progression de l'envoi et affiche un toast à la fin", async () => {
    const success = vi.spyOn(TestBed.inject(ToastService), 'success');
    component.onFileSelected(fileEvent());
    await fixture.whenStable();

    const req = http.expectOne((r) => r.url.endsWith('/attachments/'));
    expect(req.request.reportProgress).toBe(true);
    req.flush({});

    expect(success).toHaveBeenCalledWith('TOAST.SUCCESS.FILE_SENT');
  });

  it('supprime un message après confirmation', async () => {
    confirmDialog.acceptNext();
    const message = { id: 'm1', sender: 'u1', is_deleted: false } as ChatMessage;
    component.deleteMessage(message);
    await fixture.whenStable();

    const req = http.expectOne((r) => r.method === 'DELETE' && r.url.endsWith('/messages/m1/'));
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(fakeSocket.markDeleted).toHaveBeenCalledWith('m1');
  });

  it("ne supprime rien si l'utilisateur annule la modale", async () => {
    confirmDialog.cancelNext();
    component.deleteMessage({ id: 'm1', sender: 'u1', is_deleted: false } as ChatMessage);
    await fixture.whenStable();

    http.expectNone((r) => r.method === 'DELETE');
  });

  it("ne propose pas de supprimer le message d'un autre", () => {
    expect(component.canDelete({ id: 'm2', sender: 'quelqu-un', is_deleted: false } as ChatMessage)).toBe(false);
  });

  // Répond à la requête des channels lancée par ngOnInit avec un channel de groupe.
  function loadGroup(members: ChannelMember[]): void {
    component.channelId.set('c1');
    http
      .expectOne('/api/channels/')
      .flush([{ id: 'c1', name: 'projet', type: 'GROUP', created_by: 'u1', created_at: '2026-01-01T00:00:00Z', members }]);
  }

  // Charge le profil de l'utilisateur connecté (le back le renvoie à /users/me/).
  function loadMe(id: string, role: 'ADMIN' | 'MODERATOR' | 'USER' = 'USER'): void {
    const currentUser = TestBed.inject(CurrentUser);
    currentUser.load().subscribe();
    http.expectOne(`${environment.apiUrl}/users/me/`).flush({ id, username: 'me', email: 'me@test', role });
  }

  it("propose d'ajouter un membre quand on est admin du channel", () => {
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }]);

    expect(component.canAddMember()).toBe(true);
  });

  it("ne propose pas d'ajouter un membre quand on est simple membre", () => {
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob', role: 'MEMBER' }]);

    expect(component.canAddMember()).toBe(false);
  });

  it("propose d'ajouter un membre quand on est modérateur global, même simple membre du channel", () => {
    loadMe('u2', 'MODERATOR');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob', role: 'MEMBER' }]);

    expect(component.canAddMember()).toBe(true);
  });

  it("ne propose pas d'ajouter un membre dans une conversation privée, même admin", () => {
    loadMe('u1');
    component.channelId.set('c1');
    http.expectOne('/api/channels/').flush([
      { id: 'c1', name: null, type: 'PRIVATE', created_by: 'u1', created_at: '2026-01-01T00:00:00Z', members: [{ id: 'u1', username: 'alice', role: 'ADMIN' }] },
    ]);

    expect(component.canAddMember()).toBe(false);
  });

  // Simule un événement de modération envoyé par le back sur la socket.
  function receive(event: MemberEvent): void {
    fakeSocket.memberEvents.next(event);
  }

  it('affiche les membres du channel et les met à jour quand un membre est ajouté', () => {
    loadGroup([{ id: 'u1', username: 'alice' }]);

    receive({ type: 'member_added', member: { id: 'u2', username: 'carol' } });

    expect(component.members().map((m) => m.username)).toEqual(['alice', 'carol']);
  });

  it('retire de la liste un membre banni par quelqu’un d’autre', () => {
    loadGroup([{ id: 'u1', username: 'alice' }, { id: 'u2', username: 'carol' }]);

    receive({ type: 'member_banned', member: { id: 'u2' }, reason: 'spam' });

    expect(component.members().map((m) => m.username)).toEqual(['alice']);
  });

  it('quitte la conversation quand on est soi-même retiré', () => {
    const router = TestBed.inject(Router);
    const navigate = vi.spyOn(router, 'navigate');
    vi.spyOn(TestBed.inject(CurrentUser), 'profile').mockReturnValue({ id: 'u2' } as never);
    loadGroup([{ id: 'u1', username: 'alice' }, { id: 'u2', username: 'bob' }]);

    receive({ type: 'member_removed', member: { id: 'u2' } });

    expect(navigate).toHaveBeenCalledWith(['/chat']);
    expect(fakeSocket.close).toHaveBeenCalled();
  });

  it('affiche un toast quand quelqu’un d’autre est banni', () => {
    const info = vi.spyOn(TestBed.inject(ToastService), 'info');
    loadGroup([{ id: 'u1', username: 'alice' }, { id: 'u2', username: 'carol' }]);

    receive({ type: 'member_banned', member: { id: 'u2' }, reason: 'spam' });

    expect(info).toHaveBeenCalledWith(
      'CHAT.EVENT.member_banned',
      expect.objectContaining({ username: expect.any(String) }),
    );
  });

  it('affiche le nom du membre retiré dans le toast', () => {
    // L'événement de retrait ne porte que l'id : le nom doit venir de la liste, avant qu'on la modifie.
    const info = vi.spyOn(TestBed.inject(ToastService), 'info');
    loadGroup([{ id: 'u1', username: 'alice' }, { id: 'u2', username: 'carol' }]);

    receive({ type: 'member_removed', member: { id: 'u2' } });

    expect(info).toHaveBeenCalledWith('CHAT.EVENT.member_removed', { username: 'carol' });
  });

  // --- Modération : qui peut kick / ban, et sur qui ---

  it("propose de kicker quand on est admin du channel", () => {
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    expect(component.canKick({ id: 'u2', username: 'bob' })).toBe(true);
  });

  it("propose de kicker quand on est modérateur global, même simple membre du channel", () => {
    loadMe('u2', 'MODERATOR');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    // Un modérateur global ne peut pas retirer l'admin du channel...
    expect(component.canKick({ id: 'u1', username: 'alice', role: 'ADMIN' })).toBe(false);
    // ...mais peut retirer un simple membre.
    expect(component.canKick({ id: 'u3', username: 'carol', role: 'MEMBER' })).toBe(true);
  });

  it("ne propose pas de kicker quand on est simple membre", () => {
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    expect(component.canKick({ id: 'u1', username: 'alice' })).toBe(false);
  });

  it("ne propose pas de kicker un admin du channel quand on est soi-même admin du channel", () => {
    // Deux admins d'un même channel sont pairs : ni l'un ni l'autre n'a autorité sur l'autre.
    loadMe('u1');
    loadGroup([
      { id: 'u1', username: 'alice', role: 'ADMIN' },
      { id: 'u2', username: 'bob', role: 'ADMIN' },
      { id: 'u3', username: 'carol' },
    ]);

    expect(component.canKick({ id: 'u2', username: 'bob', role: 'ADMIN' })).toBe(false);
    expect(component.canKick({ id: 'u3', username: 'carol', role: 'MEMBER' })).toBe(true);
  });

  it("propose de kicker un admin du channel quand on est admin global", () => {
    loadMe('u1', 'ADMIN');
    loadGroup([
      { id: 'u1', username: 'alice', role: 'ADMIN' },
      { id: 'u2', username: 'bob', role: 'ADMIN' },
    ]);

    expect(component.canKick({ id: 'u2', username: 'bob', role: 'ADMIN' })).toBe(true);
  });

  it("ne propose pas de se kicker soi-même", () => {
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    expect(component.canKick({ id: 'u1', username: 'alice' })).toBe(false);
  });

  it("ne propose pas de kicker dans une conversation privée", () => {
    // La liste des membres n'y est pas affichée : la modération non plus.
    loadMe('u1');
    component.channelId.set('c1');
    http.expectOne('/api/channels/').flush([
      { id: 'c1', name: null, type: 'PRIVATE', created_by: 'u1', created_at: '2026-01-01T00:00:00Z', members: [{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }] },
    ]);

    expect(component.canKick({ id: 'u2', username: 'bob' })).toBe(false);
  });

  it('kick un membre après confirmation', async () => {
    component.kick({ id: 'u2', username: 'bob' });
    await fixture.whenStable();
    // La modale est demandée avec la question de kick, et marquée destructive.
    expect(confirmDialog.requests[0].title).toBe('CHAT.CONFIRM_KICK');
    expect(confirmDialog.requests[0].danger).toBe(true);

    const req = http.expectOne((r) => r.url.endsWith('/remove-member/'));
    expect(req.request.body).toEqual({ user_id: 'u2' });
    req.flush({});
  });

  it("ne kick rien si l'utilisateur annule", async () => {
    confirmDialog.cancelNext();
    component.kick({ id: 'u2', username: 'bob' });
    await fixture.whenStable();

    http.expectNone((r) => r.url.endsWith('/remove-member/'));
  });

  it('bannit un membre après confirmation', async () => {
    component.ban({ id: 'u2', username: 'bob' });
    await fixture.whenStable();

    const req = http.expectOne((r) => r.url.endsWith('/ban-member/'));
    expect(req.request.body).toEqual({ user_id: 'u2', reason: '' });
    req.flush({});
  });

  // --- Quitter / supprimer le channel ---

  it("propose de quitter le channel à tout membre, même simple", () => {
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    expect(component.canLeave()).toBe(true);
  });

  it("ne propose pas de quitter une conversation privée", () => {
    loadMe('u1');
    component.channelId.set('c1');
    http.expectOne('/api/channels/').flush([
      { id: 'c1', name: null, type: 'PRIVATE', created_by: 'u1', created_at: '2026-01-01T00:00:00Z', members: [{ id: 'u1', username: 'alice' }, { id: 'u2', username: 'bob' }] },
    ]);

    expect(component.canLeave()).toBe(false);
  });

  it('quitte le channel et revient à la liste', async () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    component.leave();
    await fixture.whenStable();

    http
      .expectOne((r) => r.url.endsWith('/leave/'))
      .flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith(['/chat']);
    expect(fakeSocket.close).toHaveBeenCalled();
  });

  it("ne quitte rien si l'utilisateur annule", async () => {
    confirmDialog.cancelNext();
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    component.leave();
    await fixture.whenStable();

    http.expectNone((r) => r.url.endsWith('/leave/'));
  });

  it("demande un successeur quand le dernier admin quitte", async () => {
    loadMe('u1');
    loadGroup([
      { id: 'u1', username: 'alice', role: 'ADMIN' },
      { id: 'u2', username: 'bob' },
      { id: 'u3', username: 'carol' },
    ]);

    component.leave();
    await fixture.whenStable();

    http.expectNone((r) => r.url.endsWith('/leave/'));
    expect(component.successorRequired()).toBe(true);
    expect(component.successors().map((m) => m.username)).toEqual(['bob', 'carol']);
  });

  it('quitte en désignant le successeur choisi', async () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    // Le choix du successeur vient déjà de la modale d'admin : pas de seconde confirmation.
    component.chooseSuccessor('u2');
    await fixture.whenStable();

    const req = http.expectOne((r) => r.url.endsWith('/leave/'));
    expect(req.request.body).toEqual({ successor_id: 'u2' });
    req.flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith(['/chat']);
    expect(confirmDialog.requests).toHaveLength(0);
  });

  it("propose de supprimer le channel quand on est son admin", () => {
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }]);

    expect(component.canDeleteChannel()).toBe(true);
  });

  it("ne propose pas de supprimer le channel à un modérateur global qui n'en est pas admin", () => {
    loadMe('u2', 'MODERATOR');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    expect(component.canDeleteChannel()).toBe(false);
  });

  it('supprime le channel et revient à la liste', async () => {
    const navigate = vi.spyOn(TestBed.inject(Router), 'navigate').mockResolvedValue(true);
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }]);

    component.deleteChannel();
    await fixture.whenStable();
    expect(confirmDialog.requests[0].danger).toBe(true);

    http.expectOne((r) => r.method === 'DELETE' && r.url.endsWith('/channels/c1/')).flush(null, { status: 204, statusText: 'No Content' });
    expect(navigate).toHaveBeenCalledWith(['/chat']);
    expect(fakeSocket.close).toHaveBeenCalled();
  });

  it("ne supprime pas le channel si l'utilisateur annule", async () => {
    confirmDialog.cancelNext();
    loadMe('u1');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }]);

    component.deleteChannel();
    await fixture.whenStable();

    http.expectNone((r) => r.method === 'DELETE');
  });

  it('affiche le rôle admin dans la liste des membres', () => {
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob', role: 'MEMBER' }]);

    expect(component.members().find((m) => m.username === 'alice')?.role).toBe('ADMIN');
  });

  it('met à jour le rôle quand un nouvel admin est nommé en direct', () => {
    loadMe('u2');
    loadGroup([{ id: 'u1', username: 'alice', role: 'ADMIN' }, { id: 'u2', username: 'bob' }]);

    receive({ type: 'member_removed', member: { id: 'u1' }, new_admin: { id: 'u2', username: 'bob' } });

    expect(component.members().map((m) => [m.username, m.role])).toEqual([['bob', 'ADMIN']]);
  });
});
