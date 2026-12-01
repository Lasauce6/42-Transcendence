export type ChannelType = 'PRIVATE' | 'GROUP' | 'PUBLIC';

export interface ChannelMember {
  id: string;
  username: string;
  avatar?: string | null;
  // Rôle dans le channel ('ADMIN' | 'MEMBER') : seul un admin peut ajouter des membres.
  role?: string;
}

export interface LastMessage {
  content: string;
  sender_username: string;
  created_at: string;
}

export interface Channel {
  id: string;
  name: string | null;
  type: ChannelType;
  created_by: string;
  created_at: string;
  members?: ChannelMember[];
  last_message?: LastMessage | null;
  unread_count?: number;
}

export interface ChatMessage {
  id: string;
  channel: string;
  sender: string;
  sender_username: string;
  sender_avatar?: string | null;
  content: string;
  is_deleted: boolean;
  created_at: string;
  updated_at: string;
  attachments?: Attachment[];
}

// Un fichier joint à un message.
export interface Attachment {
  id: string;
  name: string;
  content_type: string;
  size: number;
  url: string;
}

// Membre tel que décrit par le back dans un événement de modération
// (backend/chat/services.py → member_data). Pour un ajout, le back envoie
// toujours le nom et l'avatar ; pour un retrait ou un ban, seulement l'id.
export type MemberEventMember = ChannelMember | { id: string };

// Événement de modération envoyé par le back sur le websocket du channel
// (backend/chat/views.py → send_channel_event).
export type MemberEvent =
  | { type: 'message_deleted'; id: string }
  | { type: 'member_added'; member: ChannelMember }
  // Un départ d'admin peut désigner un successeur, promu admin du channel.
  | { type: 'member_removed'; member: { id: string }; new_admin?: { id: string; username: string } }
  | { type: 'member_banned'; member: { id: string }; reason?: string };
