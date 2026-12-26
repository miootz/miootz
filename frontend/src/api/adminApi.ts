import { apiFetch, parseApiError } from './client';

export type WaitlistMode = 'broadcast' | 'auto_promote';

export type TeamAssignmentMode = 'auto-balanced' | 'balanced' | 'random';

export interface MeetupCreateBody {
  start_time: string;
  location: string;
  fee?: number;
  /** Free-text price label (e.g. "8 credits") — shown instead of the numeric fee. */
  fee_text?: string | null;
  min_players?: number;
  max_players?: number;
  latitude?: number | null;
  longitude?: number | null;
  waitlist_mode?: WaitlistMode;
  team_assignment_mode?: TeamAssignmentMode;
  /** When true (default), push-notify all users with join links for this meetup. */
  send_push_notifications?: boolean;
}

export interface MeetupUpdateBody {
  start_time?: string;
  location?: string;
  fee?: number;
  /** Free-text price label (e.g. "8 credits") — shown instead of the numeric fee. */
  fee_text?: string | null;
  min_players?: number;
  max_players?: number;
  latitude?: number | null;
  longitude?: number | null;
  waitlist_mode?: WaitlistMode;
  team_assignment_mode?: TeamAssignmentMode;
}

/** Recurring schedule + defaults (admin `/admin/game-templates`). */
export interface GameTemplatePayload {
  name: string;
  timezone: string;
  weekday: number;
  hour: number;
  minute: number;
  announce_timezone: string;
  announce_weekday: number;
  announce_hour: number;
  announce_minute: number;
  location: string;
  fee: number;
  /** Free-text price label (e.g. "8 credits") — shown instead of the numeric fee. */
  fee_text?: string | null;
  min_players: number;
  max_players: number;
  latitude?: number | null;
  longitude?: number | null;
  waitlist_mode: WaitlistMode;
  team_assignment_mode: TeamAssignmentMode;
  is_active: boolean;
  match_duration_minutes?: number;
  /** When true, a tie is additionally recorded as a draw for statistics. */
  allows_draws?: boolean;
}

export type GameTemplateRow = GameTemplatePayload & {
  id: number;
  materialized_meetup_count?: number;
  /** Next scheduled announce run (UTC ISO), null when template inactive. */
  next_announce_at?: string | null;
  /** Next scheduled kickoff (UTC ISO), null when template inactive. */
  next_occurrence_at?: string | null;
};

async function jsonOrThrow<T>(r: Response): Promise<T> {
  if (!r.ok) throw new Error(await parseApiError(r));
  return r.json() as Promise<T>;
}

export async function adminCreateMeetup(
  body: MeetupCreateBody
): Promise<{ id: number } & Record<string, unknown>> {
  const r = await apiFetch('/meetups/', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminUpdateMeetup(
  id: number,
  body: MeetupUpdateBody
): Promise<{ status: string }> {
  const r = await apiFetch(`/meetups/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminDeleteMeetup(id: number): Promise<{ status: string }> {
  const r = await apiFetch(`/meetups/${id}`, { method: 'DELETE' });
  return jsonOrThrow(r);
}

export async function adminReshuffleTeams(
  meetupId: number,
  body?: { teams: string[][]; locked: string[] }
): Promise<{ status: string; content_revision?: number }> {
  const r = await apiFetch(`/meetups/${meetupId}/teams/reshuffle`, {
    method: 'POST',
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  return jsonOrThrow(r);
}

export interface AdjustTeamsResponse {
  operation: 'expand' | 'contract';
  max_teams: number;
  teams: Array<{
    id: string;
    name: string;
    players: Array<{
      id: string;
      name: string;
      skillScore: number;
      isLocked: boolean;
      profilePic?: string | null;
      primarySpecialty?: string | null;
      secondarySpecialty?: string | null;
      calculatedSkill?: number | null;
    }>;
  }>;
  promoted_user_ids?: number[];
  returned_user_ids?: number[];
  content_revision: number;
}

export async function adminAdjustTeams(
  meetupId: number,
  operation: 'expand' | 'contract',
  numTeams: number = 1
): Promise<AdjustTeamsResponse> {
  const r = await apiFetch(`/meetups/${meetupId}/teams/adjust`, {
    method: 'POST',
    body: JSON.stringify({ operation, num_teams: numTeams }),
  });
  return jsonOrThrow(r);
}

export type AdminAttendanceStatus = 'confirmed' | 'waitlisted' | 'cancelled';

export async function adminMoveAttendance(
  meetupId: number,
  userId: number,
  newStatus: AdminAttendanceStatus
): Promise<{ status: string }> {
  const q = new URLSearchParams({
    user_id: String(userId),
    new_status: newStatus,
  });
  const r = await apiFetch(`/meetups/${meetupId}/admin/move?${q}`, {
    method: 'POST',
  });
  return jsonOrThrow(r);
}

export async function adminRemoveAttendance(
  meetupId: number,
  userId: number
): Promise<{ status: string }> {
  const r = await apiFetch(`/meetups/${meetupId}/attendance/${userId}`, {
    method: 'DELETE',
  });
  return jsonOrThrow(r);
}

export async function adminRemoveAttendanceEntry(
  meetupId: number,
  userId: number
): Promise<{ status: string }> {
  const r = await apiFetch(`/meetups/${meetupId}/admin/attendance/${userId}`, {
    method: 'DELETE',
  });
  return jsonOrThrow(r);
}

export async function adminAddAttendance(
  meetupId: number,
  userId: number
): Promise<{ status: string }> {
  const q = new URLSearchParams({
    user_id: String(userId),
  });
  const r = await apiFetch(`/meetups/${meetupId}/admin/attendance?${q}`, {
    method: 'POST',
  });
  return jsonOrThrow(r);
}

export async function adminListGameTemplates(): Promise<{
  items: GameTemplateRow[];
}> {
  const r = await apiFetch('/game-templates/');
  return jsonOrThrow(r);
}

export async function adminGetGameTemplate(id: number): Promise<GameTemplateRow> {
  const r = await apiFetch(`/game-templates/${id}`);
  return jsonOrThrow(r);
}

export async function adminCreateGameTemplate(
  body: GameTemplatePayload
): Promise<GameTemplateRow> {
  const r = await apiFetch('/game-templates/', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminUpdateGameTemplate(
  id: number,
  body: Partial<GameTemplatePayload>
): Promise<GameTemplateRow> {
  const r = await apiFetch(`/game-templates/${id}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminDeleteGameTemplate(
  id: number
): Promise<{ status: string }> {
  const r = await apiFetch(`/game-templates/${id}`, { method: 'DELETE' });
  return jsonOrThrow(r);
}

export async function adminRunRecurringNow(): Promise<{
  status: string;
  templates_checked: number;
  meetups_created: number;
}> {
  const r = await apiFetch('/meetups/recurring/run-now', { method: 'POST' });
  return jsonOrThrow(r);
}

export async function adminSendTestPush(): Promise<{
  sent: number;
  failed: number;
  expired: number;
}> {
  const r = await apiFetch('/users/me/push/test', { method: 'POST' });
  return jsonOrThrow(r);
}

export async function adminExportData(): Promise<Blob> {
  const response = await apiFetch('/admin/export');
  if (!response.ok) throw new Error(await parseApiError(response));
  return response.blob();
}

export async function adminCreateUser(body: {
  first_name: string;
  last_name: string;
  calculated_skill: number | null;
}): Promise<AdminUserRow> {
  const r = await apiFetch('/users', {
    method: 'POST',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminGenerateInvite(userId: number): Promise<{
  token: string;
  invite_link: string;
  expires_at: string;
}> {
  const r = await apiFetch(`/users/${userId}/invite`, {
    method: 'POST',
  });
  return jsonOrThrow(r);
}

export type AdminUserRow = {
  id: number;
  display_name: string | null;
  username: string | null;
  avatar_url: string | null;
  calculated_skill: number | null;
  seed_skill: number | null;
  pac: number | null;
  dri: number | null;
  sho_override?: number | null;
  pas_override?: number | null;
  def_override?: number | null;
  primary_specialty: string | null;
  secondary_specialty: string | null;
  is_admin: boolean;
  is_guest: boolean;
  has_passkey?: boolean;
  disabled_at?: string | null;
};

export interface AdminUserUpdate {
  seed_skill?: number | null;
  pac?: number | null;
  dri?: number | null;
  sho_override?: number | null;
  pas_override?: number | null;
  def_override?: number | null;
  primary_specialty?: string | null;
  secondary_specialty?: string | null;
  is_admin?: boolean;
  disabled?: boolean;
  display_name?: string | null;
}

export async function adminListUsers(options?: {
  q?: string;
  limit?: number;
  offset?: number;
}): Promise<{ items: AdminUserRow[]; total: number }> {
  const p = new URLSearchParams();
  if (options?.q) p.set('q', options.q);
  if (options?.limit != null) p.set('limit', String(options.limit));
  if (options?.offset != null) p.set('offset', String(options.offset));
  const qs = p.toString();
  const r = await apiFetch(`/users${qs ? `?${qs}` : ''}`);
  return jsonOrThrow(r);
}

export interface PlayerHistoryRow {
  meetup_id: number;
  start_time: string;
  location: string;
  status: 'confirmed' | 'waitlisted' | 'cancelled';
  previous_status: string | null;
  joined_at: string;
  score_team: number | null;
  score_individual: number | null;
  rating_avg: number | null;
  goals: number;
  assists: number;
  cleansheets: number;
  perf_effect: number | null;
  weather_hero: { granted: boolean; used: boolean; tombstoned: boolean };
}

export interface PlayerHistory {
  user: AdminUserRow;
  stats: {
    games_played: number;
    season_games: number;
    average_rating: number;
    total_ratings: number;
    skill_level: number;
  };
  history: { items: PlayerHistoryRow[]; total: number };
}

export async function adminGetPlayerHistory(
  userId: number,
  options?: { limit?: number; offset?: number }
): Promise<PlayerHistory> {
  const p = new URLSearchParams();
  if (options?.limit != null) p.set('limit', String(options.limit));
  if (options?.offset != null) p.set('offset', String(options.offset));
  const qs = p.toString();
  const r = await apiFetch(`/users/${userId}/history${qs ? `?${qs}` : ''}`);
  return jsonOrThrow(r);
}

export interface RatingBreakdown {
  computed_scores: boolean;
  calculated_skill: number | null;
  baseline: { seed: number | null; peer: number | null; value: number | null };
  attributes: {
    key: "sho" | "pas" | "def" | "pac" | "dri";
    score: number | null;
    weight: number;
    delta: number;
    note: string | null;
  }[];
  peer_adjustment: { value: number; delta: number } | null;
  miss_streak: number;
  miss_decay: number;
  peer_half_life_meetups: number;
  peer_share: number;
  meetup_influence: Record<string, number>;
}

export async function adminGetRatingBreakdown(
  userId: number
): Promise<RatingBreakdown> {
  const r = await apiFetch(`/users/${userId}/rating-breakdown`);
  return jsonOrThrow(r);
}

export async function adminUpdateUser(
  userId: number,
  body: AdminUserUpdate
): Promise<{ message: string }> {
  const r = await apiFetch(`/users/${userId}`, {
    method: 'PATCH',
    body: JSON.stringify(body),
  });
  return jsonOrThrow(r);
}

export async function adminDeleteUser(userId: number): Promise<{ message: string }> {
  const r = await apiFetch(`/users/${userId}`, { method: 'DELETE' });
  return jsonOrThrow(r);
}

export async function adminGrantWeatherHero(
  meetupId: number,
  userId: number
): Promise<{ granted: boolean }> {
  const r = await apiFetch(
    `/meetups/${meetupId}/awards/weather-hero/user/${userId}`,
    { method: 'POST' }
  );
  return jsonOrThrow(r);
}

export async function adminRemoveWeatherHero(
  meetupId: number,
  userId: number
): Promise<{ removed: number }> {
  const r = await apiFetch(
    `/meetups/${meetupId}/awards/weather-hero/user/${userId}`,
    { method: 'DELETE' }
  );
  return jsonOrThrow(r);
}

export async function adminGetAvailableWeatherHeroAwards(
  userId: number
): Promise<{ available: number }> {
  const r = await apiFetch(`/users/${userId}/weather-hero/available`);
  return jsonOrThrow(r);
}

export async function adminGrantGlobalWeatherHero(
  userId: number
): Promise<{ granted: boolean }> {
  const r = await apiFetch(`/users/${userId}/weather-hero/global`, { method: 'POST' });
  return jsonOrThrow(r);
}

export async function adminRemoveGlobalWeatherHero(
  userId: number
): Promise<{ removed: boolean }> {
  const r = await apiFetch(`/users/${userId}/weather-hero/global`, { method: 'DELETE' });
  return jsonOrThrow(r);
}

export type AdminInviteRow = {
  user_id: number;
  display_name: string;
  purpose: 'invite' | 'recovery';
  created_at: string;
  expires_at: string;
  used: boolean;
};

export async function adminListInvites(options?: {
  limit?: number;
  offset?: number;
}): Promise<AdminInviteRow[]> {
  const p = new URLSearchParams();
  if (options?.limit != null) p.set('limit', String(options.limit));
  if (options?.offset != null) p.set('offset', String(options.offset));
  const qs = p.toString();
  const r = await apiFetch(`/invites/admin/list${qs ? `?${qs}` : ''}`);
  return jsonOrThrow(r);
}
