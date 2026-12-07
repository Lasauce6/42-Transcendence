import { inject, Injectable, signal } from '@angular/core';
import { Subject } from 'rxjs';
import { environment } from '@env/environment';
import { ChatMessage, Attachment, MemberEvent } from '@core/models/chat.model';
import { ChatService } from '@core/services/chat';
import { AuthService } from '@features/auth/auth';

// Format d'un message envoyé par le back sur le websocket (consumers.py → chat_message).
interface WsMessage {
  id: string;
  message: string;
  sender: string;
  sender_id: string;
  sender_avatar?: string | null;
  created_at: string;
  attachments?: Attachment[];
}

// Dit si un message du websocket est un événement de modération et non un message de chat.
function isMemberEvent(data: WsMessage | MemberEvent): data is MemberEvent {
  return 'type' in data;
}

// Temps d'attente avant de retenter une connexion (en millisecondes).
const RETRY_DELAY = 3000;

// Gère la connexion websocket d'une conversation et la liste de ses messages.
@Injectable()
export class ChatSocket {
  private readonly auth = inject(AuthService);
  private readonly chat = inject(ChatService);

  readonly messages = signal<ChatMessage[]>([]);
  readonly connected = signal(false);
  // Changements de membres reçus du serveur (ajout, retrait, bannissement).
  readonly memberEvents = new Subject<MemberEvent>();
  // La conversation n'est plus accessible (supprimée, ou on n'en fait plus partie).
  readonly unavailable = new Subject<void>();

  private ws: WebSocket | null = null;
  private channelId = '';
  private retryTimer = 0;
  private closedByUs = false;

  // Ouvre la connexion pour la conversation donnée.
  open(channelId: string): void {
    this.close();
    this.channelId = channelId;
    this.messages.set([]);
    this.closedByUs = false;
    this.connect();
  }

  // Place l'historique au début de la liste, puis remet les messages reçus en direct.
  setHistory(history: ChatMessage[]): void {
    const liveMessages = this.messages();
    this.messages.set(history);
    for (const msg of liveMessages) {
      this.addMessage(msg);
    }
  }

  // Envoie un message et renvoie true si l'envoi a pu se faire.
  send(content: string): boolean {
    const text = content.trim();
    if (text === '' || this.ws === null || !this.connected()) {
      return false;
    }
    this.ws.send(JSON.stringify({ message: text }));
    return true;
  }

  // Affiche un message comme supprimé (sans ses fichiers).
  markDeleted(messageId: string): void {
    this.messages.update((list) =>
      list.map((m) => (m.id === messageId ? { ...m, is_deleted: true, attachments: [] } : m)),
    );
  }

  // Ferme la connexion et annule toute tentative de reconnexion.
  close(): void {
    this.closedByUs = true;
    window.clearTimeout(this.retryTimer);
    if (this.ws !== null) {
      this.ws.close();
      this.ws = null;
    }
    this.connected.set(false);
  }

  // Récupère un token valide (renouvelé si besoin), puis ouvre le websocket.
  private connect(): void {
    const channelId = this.channelId;
    this.auth.freshToken().subscribe({
      next: (token) => {
        // Entre-temps, on a pu fermer ou changer de conversation.
        if (token && !this.closedByUs && channelId === this.channelId) {
          this.openSocket(token);
        }
      },
      error: () => {}, // refresh impossible : l'utilisateur a été déconnecté
    });
  }

  // Crée le websocket et branche les réactions aux événements (ouvert, message, fermé).
  private openSocket(token: string): void {
    const ws = new WebSocket(`${environment.wsUrl}/chat/${this.channelId}/?token=${token}`);
    this.ws = ws;
    let opened = false;

    ws.onopen = () => {
      if (this.ws !== ws) return;
      opened = true;
      this.connected.set(true);
    };

    ws.onmessage = (event) => {
      if (this.ws !== ws) return;
      const data = JSON.parse(event.data);
      // Le channel vient d'être supprimé par son admin.
      if (data.type === 'channel_deleted') {
        this.close();
        this.unavailable.next();
        return;
      }
      this.receive(data);
    };

    ws.onclose = () => {
      if (this.ws !== ws) return;
      this.ws = null;
      this.connected.set(false);
      if (this.closedByUs) return;

      // Le serveur a refusé la connexion (le token est pourtant valide) :
      // le channel n'existe plus ou on n'en est plus membre. Inutile de réessayer en boucle.
      if (!opened) {
        this.closedByUs = true;
        this.unavailable.next();
        return;
      }
      // Coupure en cours de route (serveur redémarré, réseau…) : on retente.
      this.retryTimer = window.setTimeout(() => this.connect(), RETRY_DELAY);
    };
  }

  // Transforme un message du websocket au format de l'appli et l'ajoute à la liste,
  // ou applique un événement de modération (message supprimé, membre ajouté/retiré/banni).
  private receive(data: WsMessage | MemberEvent): void {
    if (isMemberEvent(data)) {
      if (data.type === 'message_deleted') {
        this.markDeleted(data.id);
      } else {
        this.memberEvents.next(data);
      }
      return;
    }

    if (this.hasMessage(data.id)) {
      return;
    }

    const msg: ChatMessage = {
      id: data.id,
      channel: this.channelId,
      sender: data.sender_id,
      sender_username: data.sender,
      sender_avatar: data.sender_avatar ?? null,
      content: data.message,
      attachments: data.attachments ?? [],
      is_deleted: false,
      created_at: data.created_at,
      updated_at: data.created_at,
    };
    this.addMessage(msg);
    // Fait remonter la conversation en haut de la liste (#7).
    this.chat.bump(this.channelId, msg.content, msg.sender_username);
  }

  // Ajoute un message à la fin de la liste, sauf s'il y est déjà.
  private addMessage(msg: ChatMessage): void {
    if (!this.hasMessage(msg.id)) {
      this.messages.update((list) => [...list, msg]);
    }
  }

  // Dit si un message avec cet id est déjà dans la liste.
  private hasMessage(id: string): boolean {
    return this.messages().some((m) => m.id === id);
  }
}