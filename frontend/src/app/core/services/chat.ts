import { HttpClient, HttpErrorResponse, HttpEvent } from '@angular/common/http';
import { computed, inject, Injectable, signal } from '@angular/core';
import { catchError, map, Observable, switchMap, tap, throwError } from 'rxjs';
import { environment } from '@env/environment';
import { Channel, ChannelMember, ChannelType, ChatMessage, MemberEvent } from '@core/models/chat.model';
import { CurrentUser } from '@core/services/current-user';

@Injectable({
  providedIn: 'root',
})
export class ChatService {
  private readonly http = inject(HttpClient);
  private readonly url = `${environment.apiUrl}/channels/`;
  private readonly currentUser = inject(CurrentUser);

  private readonly _channels = signal<Channel[]>([]);

  readonly channels = computed(() =>
    [...this._channels()].sort((a, b) => lastActivity(b).localeCompare(lastActivity(a))),
  );

  // En privé, l'autre personne de la conversation.
  otherMember(c: Channel): ChannelMember | undefined {
    if (c.type !== 'PRIVATE' || !c.members) return undefined;
    const me = this.currentUser.profile()?.id;
    return c.members.find((m) => m.id !== me);
  }

  // En privé, on affiche l'autre personne ; sinon le nom du channel.
  displayName(c: Channel): string {
    return this.otherMember(c)?.username ?? c.name ?? '';
  }

  avatarOf(c: Channel): string | null {
    return this.otherMember(c)?.avatar ?? null;
  }

  loadChannels(): Observable<Channel[]> {
    return this.http.get<Channel[]>(this.url).pipe(tap((list) => this._channels.set(list)));
  }

  createChannel(name: string, type: ChannelType = 'PRIVATE'): Observable<Channel> {
    return this.http
      .post<Channel>(this.url, { name, type })
      .pipe(tap((channel) => this._channels.update((list) => [channel, ...list])));
  }

  bump(channelId: string, content: string, senderUsername: string): void {
    const created_at = new Date().toISOString();
    this._channels.update((list) =>
      list.map((c) =>
        c.id === channelId
          ? { ...c, last_message: { content, sender_username: senderUsername, created_at } }
          : c,
      ),
    );
  }

  // Applique un changement de membre reçu en direct (ajout, retrait, bannissement)
  // à la liste des membres du channel, pour que l'interface se mette à jour.
  applyMemberEvent(channelId: string, event: MemberEvent): void {
    if (event.type === 'message_deleted') {
      return;
    }
    this._channels.update((list) =>
      list.map((c) => {
        if (c.id !== channelId) {
          return c;
        }
        const members = c.members ?? [];
        const updated =
          event.type === 'member_added'
            ? [...members.filter((m) => m.id !== event.member.id), event.member]
            : members.filter((m) => m.id !== event.member.id);
        // Un admin qui part peut nommer un successeur : il devient admin du channel.
        const withSuccessor =
          event.type === 'member_removed' && event.new_admin
            ? updated.map((m) => (m.id === event.new_admin!.id ? { ...m, role: 'ADMIN' } : m))
            : updated;
        return { ...c, members: withSuccessor };
      }),
    );
  }
  // Récupère l'historique des messages d'une conversation.
  loadMessages(channelId: string): Observable<ChatMessage[]> {
    return this.http.get<ChatMessage[]>(`${this.url}${channelId}/messages/`);
  }

  // Envoie un fichier (avec un texte optionnel) dans une conversation.
  // On reçoit tous les événements HTTP pour suivre la progression de l'envoi.
  sendAttachment(channelId: string, file: File, content = ''): Observable<HttpEvent<ChatMessage>> {
    const form = new FormData();
    form.append('file', file);
    form.append('content', content);
    return this.http.post<ChatMessage>(`${this.url}${channelId}/attachments/`, form, {
      reportProgress: true,
      observe: 'events',
    });
  }

  // Supprime un message (et ses fichiers) d'une conversation.
  deleteMessage(channelId: string, messageId: string): Observable<void> {
    return this.http.delete<void>(`${this.url}${channelId}/messages/${messageId}/`);
  }

  // Retire (kick) un membre d'une conversation.
  removeMember(channelId: string, userId: string): Observable<unknown> {
    return this.http.post(`${this.url}${channelId}/remove-member/`, { user_id: userId });
  }

  // Bannit un membre d'une conversation, avec une raison optionnelle.
  banMember(channelId: string, userId: string, reason = ''): Observable<unknown> {
    return this.http.post(`${this.url}${channelId}/ban-member/`, { user_id: userId, reason });
  }

  // Quitte une conversation. Le dernier admin doit désigner un successeur.
  // En cas de refus (successeur requis), l'erreur porte `successorRequired: true`.
  leave(channelId: string, successorId?: string): Observable<void> {
    const body = successorId ? { successor_id: successorId } : {};
    return this.http
      .post<void>(`${this.url}${channelId}/leave/`, body)
      .pipe(tap(() => this._channels.update((list) => list.filter((c) => c.id !== channelId))))
      .pipe(
        catchError((e: unknown) => {
          if (e instanceof HttpErrorResponse && e.error?.successor_required) {
            return throwError(() => Object.assign(new Error('SUCCESSOR_REQUIRED'), { successorRequired: true }));
          }
          return throwError(() => e);
        }),
      );
  }

  // Supprime une conversation (réservé à l'admin du channel).
  deleteChannel(channelId: string): Observable<void> {
    return this.http
      .delete<void>(`${this.url}${channelId}/`)
      .pipe(tap(() => this._channels.update((list) => list.filter((c) => c.id !== channelId))));
  }
  // Cherche un utilisateur par son nom (le back n'a pas de recherche, on filtre la liste).
  findUser(username: string): Observable<{ id: string; username: string } | undefined> {
    return this.http
      .get<{ id: string; username: string }[]>(`${environment.apiUrl}/users/`)
      .pipe(map((users) => users.find((u) => u.username.toLowerCase() === username.toLowerCase())));
  }

  // Ajoute un utilisateur dans une conversation existante.
  addMember(channelId: string, userId: string): Observable<unknown> {
    return this.http.post(`${this.url}${channelId}/add-member/`, { user_id: userId });
  }

  // Crée un channel de groupe avec le nom choisi ; les membres s'ajoutent ensuite.
  createGroup(name: string): Observable<Channel> {
    return this.createChannel(name, 'GROUP');
  }

  // Ouvre la conversation privée avec un ami (le back la crée si elle n'existe pas encore).
  openPrivate(userId: string): Observable<Channel> {
    return this.http.post<Channel>(`${this.url}private/`, { user_id: userId }).pipe(
      tap((channel) =>
        this._channels.update((list) =>
          list.some((c) => c.id === channel.id) ? list : [channel, ...list],
        ),
      ),
    );
  }

    // Ajoute une personne à une conversation à partir de son nom d'utilisateur.
  addMemberByUsername(channelId: string, username: string): Observable<unknown> {
    return this.findUser(username).pipe(
      switchMap((user) => {
        // Personne introuvable : on renvoie une erreur.
        if (!user) {
          return throwError(() => new Error('USER_NOT_FOUND'));
        }
        return this.addMember(channelId, user.id);
      }),
    );
  }
}

function lastActivity(c: Channel): string {
  return c.last_message?.created_at ?? c.created_at;
}
