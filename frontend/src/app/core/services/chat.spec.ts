import { provideHttpClient } from '@angular/common/http';
import { provideHttpClientTesting, HttpTestingController } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { ChatService } from './chat';
import { environment } from '@env/environment';
import { Channel } from '@core/models/chat.model';

describe('ChatService', () => {
  let service: ChatService;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(ChatService);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('should be created', () => {
    expect(service).toBeTruthy();
  });

  it('trie les channels par dernière activité', () => {
    service.loadChannels().subscribe();
    http.expectOne(`${environment.apiUrl}/channels/`).flush([
      { id: 'old', name: 'a', type: 'GROUP', created_by: 'u', created_at: '2026-01-01T00:00:00Z' },
      {
        id: 'recent', name: 'b', type: 'GROUP', created_by: 'u', created_at: '2026-01-01T00:00:00Z',
        last_message: { content: 'yo', sender_username: 'x', created_at: '2026-02-01T00:00:00Z' },
      },
    ]);

    expect(service.channels().map((c) => c.id)).toEqual(['recent', 'old']);
  });

  it('crée un channel de groupe avec le nom choisi', () => {
    let createdId = '';
    service.createGroup('projet 42').subscribe((channel) => (createdId = channel.id));

    const create = http.expectOne('/api/channels/');
    expect(create.request.body).toEqual({ name: 'projet 42', type: 'GROUP' });
    create.flush({ id: 'c1', name: 'projet 42', type: 'GROUP', created_by: 'u1', created_at: '2026-01-01T00:00:00Z' });

    expect(createdId).toBe('c1');
    expect(service.channels().map((c) => c.id)).toEqual(['c1']);
  });

  it("ouvre la conversation privée avec un ami sans la dupliquer dans la liste", () => {
    const channel = { id: 'p1', name: null, type: 'PRIVATE', created_by: 'u1', created_at: '2026-01-01T00:00:00Z' };

    service.openPrivate('u2').subscribe();
    const req = http.expectOne('/api/channels/private/');
    expect(req.request.body).toEqual({ user_id: 'u2' });
    req.flush(channel);

    service.openPrivate('u2').subscribe();
    http.expectOne('/api/channels/private/').flush(channel);

    expect(service.channels().map((c) => c.id)).toEqual(['p1']);
  });

  it("ajoute un membre à partir de son nom d'utilisateur", () => {
    let done = false;
    service.addMemberByUsername('c1', 'alice').subscribe(() => (done = true));

    http.expectOne('/api/users/').flush([{ id: 'u2', username: 'alice' }]);

    const add = http.expectOne('/api/channels/c1/add-member/');
    expect(add.request.body).toEqual({ user_id: 'u2' });
    add.flush({});

    expect(done).toBe(true);
  });

  it("n'ajoute personne si le nom d'utilisateur est introuvable", () => {
    let failed = false;
    service.addMemberByUsername('c1', 'inconnu').subscribe({ error: () => (failed = true) });

    http.expectOne('/api/users/').flush([]);

    http.expectNone('/api/channels/c1/add-member/');
    expect(failed).toBe(true);
  });

  it('envoie un fichier avec son texte dans un formulaire', () => {
    const file = new File(['contenu'], 'photo.png', { type: 'image/png' });
    service.sendAttachment('c1', file, 'regarde').subscribe();

    const upload = http.expectOne('/api/channels/c1/attachments/');
    const body = upload.request.body as FormData;
    expect(upload.request.method).toBe('POST');
    expect((body.get('file') as File).name).toBe('photo.png');
    expect(body.get('content')).toBe('regarde');
    upload.flush({});
  });

  // Fabrique un channel de groupe avec les membres donnés, le place dans le service.
  function groupWithMembers(...members: { id: string; username: string }[]): Channel {
    const channel: Channel = {
      id: 'c1',
      name: 'projet',
      type: 'GROUP',
      created_by: 'u1',
      created_at: '2026-01-01T00:00:00Z',
      members,
    };
    service.loadChannels().subscribe();
    http.expectOne('/api/channels/').flush([channel]);
    return channel;
  }

  it('ajoute un membre reçu en direct dans la liste des membres', () => {
    groupWithMembers({ id: 'u1', username: 'alice' });

    service.applyMemberEvent('c1', { type: 'member_added', member: { id: 'u2', username: 'carol' } });

    expect(service.channels()[0].members?.map((m) => m.username)).toEqual(['alice', 'carol']);
  });

  it('retire un membre reçu en direct de la liste des membres', () => {
    groupWithMembers({ id: 'u1', username: 'alice' }, { id: 'u2', username: 'carol' });

    service.applyMemberEvent('c1', { type: 'member_removed', member: { id: 'u2' } });

    expect(service.channels()[0].members?.map((m) => m.username)).toEqual(['alice']);
  });

  it('retire un membre banni de la liste des membres', () => {
    groupWithMembers({ id: 'u1', username: 'alice' }, { id: 'u2', username: 'carol' });

    service.applyMemberEvent('c1', { type: 'member_banned', member: { id: 'u2' }, reason: 'spam' });

    expect(service.channels()[0].members?.map((m) => m.username)).toEqual(['alice']);
  });

  it("ne touche pas aux autres channels qu'à celui de l'événement", () => {
    groupWithMembers({ id: 'u1', username: 'alice' });

    service.applyMemberEvent('autre', { type: 'member_added', member: { id: 'u2', username: 'carol' } });

    expect(service.channels()[0].members?.map((m) => m.username)).toEqual(['alice']);
  });

  // --- Modération : kick, ban, quitter ---

  it('retire un membre du channel via remove-member', () => {
    let done = false;
    service.removeMember('c1', 'u2').subscribe(() => (done = true));

    const req = http.expectOne('/api/channels/c1/remove-member/');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ user_id: 'u2' });
    req.flush({});

    expect(done).toBe(true);
  });

  it('bannit un membre avec une raison', () => {
    let done = false;
    service.banMember('c1', 'u2', 'spam').subscribe(() => (done = true));

    const req = http.expectOne('/api/channels/c1/ban-member/');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ user_id: 'u2', reason: 'spam' });
    req.flush({});

    expect(done).toBe(true);
  });

  it('quitte le channel sans successeur', () => {
    let done = false;
    service.leave('c1').subscribe(() => (done = true));

    const req = http.expectOne('/api/channels/c1/leave/');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({});
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(done).toBe(true);
  });

  it('quitte le channel en désignant un successeur', () => {
    service.leave('c1', 'u2').subscribe();

    const req = http.expectOne('/api/channels/c1/leave/');
    expect(req.request.body).toEqual({ successor_id: 'u2' });
    req.flush(null, { status: 204, statusText: 'No Content' });
  });

  it('retire le channel de la liste après le départ', () => {
    groupWithMembers({ id: 'u1', username: 'alice' });

    service.leave('c1').subscribe();
    http.expectOne('/api/channels/c1/leave/').flush(null, { status: 204, statusText: 'No Content' });

    expect(service.channels().map((c) => c.id)).toEqual([]);
  });

  it('signale si le départ exige un successeur', () => {
    let required = false;
    service.leave('c1').subscribe({ error: (e) => (required = e.successorRequired) });

    http
      .expectOne('/api/channels/c1/leave/')
      .flush({ successor_required: true }, { status: 400, statusText: 'Bad Request' });

    expect(required).toBe(true);
  });

  it('supprime le channel via l’API', () => {
    let done = false;
    service.deleteChannel('c1').subscribe(() => (done = true));

    const req = http.expectOne('/api/channels/c1/');
    expect(req.request.method).toBe('DELETE');
    req.flush(null, { status: 204, statusText: 'No Content' });

    expect(done).toBe(true);
  });

  it('retire le channel supprimé de la liste', () => {
    groupWithMembers({ id: 'u1', username: 'alice' });

    service.deleteChannel('c1').subscribe();
    http.expectOne('/api/channels/c1/').flush(null, { status: 204, statusText: 'No Content' });

    expect(service.channels().map((c) => c.id)).toEqual([]);
  });
});

