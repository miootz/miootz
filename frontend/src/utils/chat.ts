/** Deterministic pastel color from username — matches backend logic. */
export function usernameColor(username: string): string {
  const h = username.split('').reduce((acc, c) => acc + c.charCodeAt(0), 0) & 0xffffff;
  const r = (h >> 16) & 0xff;
  const g = (h >> 8) & 0xff;
  const b = h & 0xff;
  return `#${(r ^ 0x40).toString(16).padStart(2, '0')}${(g ^ 0x30).toString(16).padStart(2, '0')}${(b ^ 0x50).toString(16).padStart(2, '0')}`;
}

/** Group consecutive messages from the same user into clusters. */
export interface ChatMessageGroup {
  /** Sender user id (from API). */
  userId: number;
  /** True when the current viewer sent these messages. */
  isMine: boolean;
  /** Shared username for the group. */
  username: string;
  /** Shared color for the group. */
  usernameColor: string;
  /** Shared avatar for the group. */
  avatarUrl: string | null;
  /** Messages in this group. */
  messages: Array<{
    id: number;
    text: string;
    time: Date;
  }>;
  /** Whether this group should show avatar/username (first group, or gap > 5 min). */
  showHeader: boolean;
  /** Whether this group should show the first message's avatar. */
  showAvatar: boolean;
}

export function groupMessages(
  messages: Array<{
    id: number;
    userId: number;
    username: string;
    usernameColor?: string | null;
    avatarUrl?: string | null;
    text: string;
    time: Date;
  }>,
  myUserId: number | null
): ChatMessageGroup[] {
  if (messages.length === 0) return [];

  const groups: ChatMessageGroup[] = [];
  let currentGroup: ChatMessageGroup | null = null;

  for (const msg of messages) {
    const lastTime = currentGroup?.messages[currentGroup.messages.length - 1]?.time;
    const gapMs = lastTime
      ? msg.time.getTime() - lastTime.getTime()
      : Infinity;
    const showHeader =
      !currentGroup ||
      currentGroup.userId !== msg.userId ||
      gapMs > 5 * 60 * 1000;

    if (showHeader && currentGroup) {
      groups.push(currentGroup);
    }

    const isMine = myUserId != null && msg.userId === myUserId;

    if (showHeader) {
      currentGroup = {
        userId: msg.userId,
        isMine,
        username: msg.username,
        usernameColor: msg.usernameColor ?? '',
        avatarUrl: msg.avatarUrl ?? null,
        messages: [{ id: msg.id, text: msg.text, time: msg.time }],
        showHeader: true,
        showAvatar: true,
      };
    } else if (currentGroup) {
      // Keep showHeader/showAvatar: the header belongs to the whole group,
      // not just its first message (avatar must stay visible for groups).
      currentGroup.messages.push({ id: msg.id, text: msg.text, time: msg.time });
    }
  }

  if (currentGroup) {
    groups.push(currentGroup);
  }

  return groups;
}

/** Truncate a date to "today", "yesterday", or the date string. */
export function formatDateHeader(date: Date): string {
  const now = new Date();
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const msgDay = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const diff = (today.getTime() - msgDay.getTime()) / (1000 * 60 * 60 * 24);

  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return date.toLocaleDateString(undefined, { weekday: 'long', month: 'short', day: 'numeric' });
}

/** Compact time format: "14:30" or "14:30:05". */
export function formatCompactTime(date: Date): string {
  return date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}
