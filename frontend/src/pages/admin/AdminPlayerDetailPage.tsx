import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
	CheckCircle2,
	Copy,
	Hourglass,
	Loader2,
	Mail,
	Share,
	Trash2,
	Trophy,
	XCircle,
} from "lucide-react";
import { QRCodeSVG } from "qrcode.react";
import { createRecoveryLink, signInWithPasskey } from "../../auth/nativePasskeys";
import {
	adminDeleteUser,
	adminGenerateInvite,
	adminGetPlayerHistory,
	adminGetRatingBreakdown,
	adminGrantWeatherHero,
	adminRemoveWeatherHero,
	adminUpdateUser,
	adminGetAvailableWeatherHeroAwards,
	adminGrantGlobalWeatherHero,
	adminRemoveGlobalWeatherHero,
	type AdminUserUpdate,
	type PlayerHistory,
	type PlayerHistoryRow,
	type RatingBreakdown,
} from "../../api/adminApi";
import { AdminBreadcrumb } from "../../components/admin/AdminBreadcrumb";
import { PaginationControls } from "../../components/PaginationControls";
import { PlayerAvatarFace } from "../../components/PlayerAvatar";
import { SkillRating } from "../../components/SkillRating";
import { StarRating } from "../../components/StarRating";
import { useToast } from "../../context/ToastContext";
import { useAuth } from "../../auth/useAuth";
import { shareLink } from "../../utils/share";
import { ATTRIBUTE_COLOR, ATTRIBUTE_MAX, ATTRIBUTE_MIN, fromAttributeScale, toAttributeScale } from "../../utils/attributeScale";
import { ToggleSwitch } from "../../components/ToggleSwitch";

const HISTORY_PAGE_SIZE = 25;

const SPECIALTIES = ["ATT", "MID", "DEF", "GK"] as const;

const ATTRIBUTE_LABELS: Record<string, string> = {
	sho: "Shooting (SHO)",
	pas: "Passing (PAS)",
	def: "Defending (DEF)",
	pac: "Pace (PAC)",
	dri: "Dribbling (DRI)",
};

const ATTRIBUTE_FIELDS = [
	{ key: "sho_override", code: "sho", label: "Shooting (SHO)", placeholder: "Automatic" },
	{ key: "pas_override", code: "pas", label: "Passing (PAS)", placeholder: "Automatic" },
	{ key: "def_override", code: "def", label: "Defending (DEF)", placeholder: "Automatic" },
	{ key: "pac", code: "pac", label: "Pace (PAC)", placeholder: "75 (default)" },
	{ key: "dri", code: "dri", label: "Dribbling (DRI)", placeholder: "75 (default)" },
] as const;
type AttributeField = (typeof ATTRIBUTE_FIELDS)[number]["key"];

const STATUS_META: Record<
	PlayerHistoryRow["status"],
	{ icon: ReactNode; label: string; className: string }
> = {
	confirmed: {
		icon: <CheckCircle2 className="h-4 w-4" aria-hidden />,
		label: "Confirmed",
		className: "text-team-a",
	},
	waitlisted: {
		icon: <Hourglass className="h-4 w-4" aria-hidden />,
		label: "Waitlisted",
		className: "text-live",
	},
	cancelled: {
		icon: <XCircle className="h-4 w-4" aria-hidden />,
		label: "Cancelled",
		className: "text-ink-faint",
	},
};

function StatBlock({ label, value }: { label: string; value: ReactNode }) {
	return (
		<div className="border border-line bg-raised p-4">
			<p className="text-2xs font-bold uppercase tracking-[0.14em] text-ink-dim">
				{label}
			</p>
			<p className="mt-2 text-3xl font-extrabold tabular-nums text-ink">
				{value}
			</p>
		</div>
	);
}

function SignedDelta({ value, digits = 2 }: { value: number; digits?: number }) {
	return (
		<span
			className={`font-bold tabular-nums ${value > 0 ? "text-team-a" : "text-live"}`}
		>
			{value > 0 ? `+${value.toFixed(digits)}` : value.toFixed(digits)}
		</span>
	);
}

export function AdminPlayerDetailPage() {
	const { showToast } = useToast();
	const { authMode } = useAuth();
	const navigate = useNavigate();
	const { userId } = useParams<{ userId: string }>();
	const id = userId ? parseInt(userId, 10) : NaN;

	const [data, setData] = useState<PlayerHistory | null>(null);
	const [breakdown, setBreakdown] = useState<RatingBreakdown | null>(null);
	const [loading, setLoading] = useState(true);
	const [notFound, setNotFound] = useState(false);
	const [historyPage, setHistoryPage] = useState(1);

	// Profile form (mirrors the loaded row)
	const [editDisplayName, setEditDisplayName] = useState("");
	const [editSeedSkill, setEditSeedSkill] = useState("");
	const [editAttributes, setEditAttributes] = useState<Partial<Record<AttributeField, string>>>({});
	const [editPrimary, setEditPrimary] = useState("");
	const [editSecondary, setEditSecondary] = useState("");
	const [editIsAdmin, setEditIsAdmin] = useState(false);
	const [saving, setSaving] = useState(false);

	// Invite
	const [inviting, setInviting] = useState(false);
	const [inviteResult, setInviteResult] = useState<{
		token: string;
		invite_link: string;
		expires_at: string;
	} | null>(null);

	// Weather Hero per-meetup management
	const [awardBusy, setAwardBusy] = useState<number | null>(null);
	
	// Global Weather Hero management
	const [availableAwards, setAvailableAwards] = useState<number | null>(null);
	const [globalAwardBusy, setGlobalAwardBusy] = useState(false);

	const loadAvailableAwards = useCallback(async () => {
		if (Number.isNaN(id)) return;
		try {
			const res = await adminGetAvailableWeatherHeroAwards(id);
			setAvailableAwards(res.available);
		} catch {
			setAvailableAwards(null);
		}
	}, [id]);

	async function handleGlobalGrant() {
		if (globalAwardBusy || Number.isNaN(id)) return;
		setGlobalAwardBusy(true);
		try {
			if (authMode !== "demo") await signInWithPasskey();
			await adminGrantGlobalWeatherHero(id);
			showToast("Global Weather Hero award granted.", "success");
			await loadAvailableAwards();
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Grant failed", "error");
		} finally {
			setGlobalAwardBusy(false);
		}
	}

	async function handleGlobalRemove() {
		if (globalAwardBusy || Number.isNaN(id)) return;
		setGlobalAwardBusy(true);
		try {
			if (authMode !== "demo") await signInWithPasskey();
			await adminRemoveGlobalWeatherHero(id);
			showToast("Global Weather Hero award removed.", "success");
			await loadAvailableAwards();
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Remove failed", "error");
		} finally {
			setGlobalAwardBusy(false);
		}
	}

	async function toggleWeatherHero(row: PlayerHistoryRow) {
		if (awardBusy != null) return;
		const wh = row.weather_hero ?? { granted: false, used: false, tombstoned: false };
		setAwardBusy(row.meetup_id);
		try {
			if (authMode !== "demo") await signInWithPasskey();
			if (wh.granted && !wh.used && !wh.tombstoned) {
				await adminRemoveWeatherHero(row.meetup_id, id);
				showToast("Weather Hero award removed.", "success");
			} else if (!wh.granted || wh.tombstoned) {
				await adminGrantWeatherHero(row.meetup_id, id);
				showToast("Weather Hero award granted.", "success");
			} else {
				showToast("This award was already redeemed.", "error");
				return;
			}
			await load(historyPage);
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Award update failed", "error");
		} finally {
			setAwardBusy(null);
		}
	}

	const welcomeLink = inviteResult?.invite_link ?? "";

	const load = useCallback(
		async (page: number) => {
			if (Number.isNaN(id)) return;
			try {
				const r = await adminGetPlayerHistory(id, {
					limit: HISTORY_PAGE_SIZE,
					offset: (page - 1) * HISTORY_PAGE_SIZE,
				});
				setData(r);
				setNotFound(false);
				setEditDisplayName(r.user.display_name || "");
				setEditSeedSkill(r.user.seed_skill?.toString() ?? "");
				setEditAttributes({});
				setEditPrimary(r.user.primary_specialty || "");
				setEditSecondary(r.user.secondary_specialty || "");
				setEditIsAdmin(r.user.is_admin);
			} catch (e) {
				if (
					e instanceof Error &&
					/404|not found/i.test(e.message)
				) {
					setNotFound(true);
				}
				setData(null);
			} finally {
				setLoading(false);
			}
		},
		[id],
	);

	const loadBreakdown = useCallback(() => {
		if (Number.isNaN(id)) return;
		void adminGetRatingBreakdown(id)
			.then(setBreakdown)
			.catch(() => setBreakdown(null));
	}, [id]);

	useEffect(() => {
		setLoading(true);
		setInviteResult(null);
		setHistoryPage(1);
		void load(1);
		void loadBreakdown();
		void loadAvailableAwards();
	}, [load, loadBreakdown, loadAvailableAwards]);

	async function saveProfile() {
		setSaving(true);
		try {
			const body: AdminUserUpdate = {};
			body.display_name = editDisplayName.trim() || null;
			body.seed_skill = editSeedSkill === "" ? null : Number(editSeedSkill);
			for (const { key } of ATTRIBUTE_FIELDS) {
				const value = editAttributes[key];
				if (value !== undefined) {
					body[key] = value === "" ? null : fromAttributeScale(Number(value));
				}
			}
			body.primary_specialty =
				(editPrimary as AdminUserUpdate["primary_specialty"]) || null;
			body.secondary_specialty =
				(editSecondary as AdminUserUpdate["secondary_specialty"]) || null;
			if (editIsAdmin !== data?.user.is_admin) {
				if (authMode !== "demo") await signInWithPasskey();
				body.is_admin = editIsAdmin;
			}
			await adminUpdateUser(id, body);
			showToast("Player updated.", "success");
			await load(historyPage);
			loadBreakdown();
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Update failed", "error");
		} finally {
			setSaving(false);
		}
	}

	async function generateInvite() {
		setInviting(true);
		setInviteResult(null);
		try {
			if (authMode !== "demo") await signInWithPasskey();
			const r = await adminGenerateInvite(id);
			setInviteResult(r);
			showToast("Invite link generated.", "success");
		} catch (err) {
			showToast(
				err instanceof Error ? err.message : "Invite generation failed",
				"error",
			);
		} finally {
			setInviting(false);
		}
	}

	async function generateRecovery() {
		setInviting(true);
		setInviteResult(null);
		try {
			await signInWithPasskey();
			const result = await createRecoveryLink(id);
			setInviteResult(result);
			showToast("Recovery link generated.", "success");
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Recovery link could not be created.", "error");
		} finally {
			setInviting(false);
		}
	}

	async function setDisabled(disabled: boolean) {
		if (!window.confirm(disabled ? "Disable this account and sign out its sessions?" : "Enable this account?")) return;
		try {
			if (authMode !== "demo") await signInWithPasskey();
			await adminUpdateUser(id, { disabled });
			await load(historyPage);
			showToast(disabled ? "Account disabled." : "Account enabled.", "success");
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Could not update account.", "error");
		}
	}

	async function copyLink(url: string) {
		try {
			await navigator.clipboard.writeText(url);
			showToast("Copied to clipboard.", "success");
		} catch {
			/* ignore */
		}
	}

	async function shareInvite(url: string) {
		const ok = await shareLink(
			url,
			"Miootz Invite",
			"Check out this Miootz invite!",
		);
		showToast(ok ? "Invite link shared!" : "Failed to share invite.", ok ? "success" : "error");
	}

	async function deletePlayer() {
		const name = data?.user
			? data.user.display_name ||
			  data.user.username ||
			  `user-${data.user.id}`
			: `user-${id}`;
		if (!confirm(`Delete "${name}"? This cannot be undone.`)) return;
		try {
			if (authMode !== "demo") await signInWithPasskey();
			await adminDeleteUser(id);
			showToast("Player deleted.", "success");
			navigate("/admin/players");
		} catch (err) {
			showToast(err instanceof Error ? err.message : "Delete failed", "error");
		}
	}

	if (loading) {
		return (
			<div className="flex justify-center py-16">
				<Loader2 className="h-6 w-6 animate-spin text-ink-faint" />
			</div>
		);
	}

	if (notFound || !data) {
		return (
			<div className="p-2 sm:p-4 max-w-4xl mx-auto space-y-6">
				<AdminBreadcrumb
					items={[
						{ label: "Admin", to: "/admin" },
						{ label: "Players", to: "/admin/players" },
						{ label: "Not found" },
					]}
				/>
				<p className="text-sm text-ink-dim py-8 text-center">
					Player not found.{" "}
					<Link to="/admin/players" className="text-live hover:underline">
						Back to players
					</Link>
				</p>
			</div>
		);
	}

	const user = data.user;
	const displayName =
		user.display_name ||
		user.username ||
		`user-${user.id}`;
	const handle = user.username ? `@${user.username}` : "";
	const stats = data.stats;
	const history = data.history;
	const historyItems = history.items;
	// Per-meetup effect on the current rating; undefined when the meetup is
	// too old or inert to influence it (backend omits those).
	const influenceFor = (row: PlayerHistoryRow) =>
		breakdown?.computed_scores
			? breakdown.meetup_influence[String(row.meetup_id)]
			: undefined;

	return (
		<div className="p-2 sm:p-4 max-w-4xl mx-auto space-y-6">
			<AdminBreadcrumb
				items={[
					{ label: "Admin", to: "/admin" },
					{ label: "Players", to: "/admin/players" },
					{ label: displayName },
				]}
			/>

			{/* Header */}
			<header className="border border-line bg-panel p-4 sm:p-6 flex items-center gap-4">
				<PlayerAvatarFace
					name={displayName}
					avatarUrl={user.avatar_url ?? undefined}
					size="lg"
				/>
				<div className="min-w-0 flex-1">
					<h1 className="flex items-center gap-2 text-xl sm:text-2xl font-bold text-ink tracking-tight">
						<span className="min-w-0 truncate">{displayName}</span>
						{user.calculated_skill != null && (
							<SkillRating score={user.calculated_skill} className="text-sm" />
						)}
					</h1>
					{handle && (
						<p className="mt-0.5 text-sm text-ink-faint truncate">
							{handle}
						</p>
					)}
				</div>
				{user.is_admin && (
					<span className="shrink-0 inline-flex items-center bg-raised px-2 py-1 text-xs font-medium text-ink-dim">
						Admin
					</span>
				)}
			</header>

			{/* Stats */}
			<section className="space-y-3">
				<h2 className="text-base sm:text-lg font-semibold text-ink">
					Stats
				</h2>
				<div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
					<StatBlock label="Games played" value={String(stats.games_played)} />
					<StatBlock label="This season" value={String(stats.season_games)} />
					<StatBlock
						label="Avg rating"
						value={stats.average_rating.toFixed(1)}
					/>
					<StatBlock
						label="Skill level"
						value={<SkillRating score={user.calculated_skill} />}
					/>
				</div>
			</section>

			{/* Rating breakdown */}
			{breakdown?.computed_scores && (
				<details className="space-y-3">
					<summary className="cursor-pointer text-base sm:text-lg font-semibold text-ink">
						Rating breakdown
					</summary>
					<div className="border border-line bg-panel px-4 sm:px-6">
						<dl className="divide-y divide-line text-sm">
							<div className="flex items-center justify-between gap-3 py-2.5">
								<dt className="text-ink-dim">Base rating</dt>
								<dd><SkillRating score={breakdown.baseline.seed} /></dd>
							</div>
							{breakdown.baseline.peer != null && (
								<div className="flex items-center justify-between gap-3 py-2.5">
									<dt className="text-ink-dim">
										Peer rating
										<span className="ml-2 text-xs text-ink-faint tabular-nums">
											weight {Math.round(breakdown.peer_share * 100)}% · half-life {breakdown.peer_half_life_meetups} meetups
										</span>
									</dt>
									<dd className="flex items-center gap-3 tabular-nums">
										<SkillRating score={breakdown.baseline.peer} />
										{breakdown.baseline.seed != null && (
											<SignedDelta value={breakdown.baseline.value! - breakdown.baseline.seed} />
										)}
									</dd>
								</div>
							)}
							{breakdown.attributes.map((attr) => (
								<div key={attr.key} className="flex items-center justify-between gap-3 py-2.5">
									<dt className={`font-medium ${ATTRIBUTE_COLOR[attr.key]}`}>
										{ATTRIBUTE_LABELS[attr.key]}
										<span className="ml-2 text-xs text-ink-faint tabular-nums">
											{Math.round(attr.weight * 100)}%
										</span>
										{attr.note && (
											<span className="block text-xs font-normal text-ink-faint">
												{attr.note}
											</span>
										)}
									</dt>
									<dd className="flex items-center gap-3 tabular-nums">
										<span className="text-ink-dim">
											{attr.score != null ? toAttributeScale(attr.score) : "—"}
										</span>
										<SignedDelta value={attr.delta} />
									</dd>
								</div>
							))}
							{breakdown.peer_adjustment && (
								<div className="flex items-center justify-between gap-3 py-2.5">
									<dt className="text-ink-dim">Peer reviews</dt>
									<dd><SignedDelta value={breakdown.peer_adjustment.delta} /></dd>
								</div>
							)}
							{breakdown.miss_decay < 0 && (
								<div className="flex items-center justify-between gap-3 py-2.5">
									<dt className="text-ink-dim">
										Miss decay
										<span className="ml-2 text-xs text-ink-faint tabular-nums">
											{breakdown.miss_streak} missed
										</span>
									</dt>
									<dd><SignedDelta value={breakdown.miss_decay} digits={1} /></dd>
								</div>
							)}
							<div className="flex items-center justify-between gap-3 py-2.5">
								<dt className="font-semibold text-ink">Current rating</dt>
								<dd><SkillRating score={breakdown.calculated_skill} className="text-base" /></dd>
							</div>
						</dl>
					</div>
				</details>
			)}

			{/* Profile */}
			<form onSubmit={(event) => { event.preventDefault(); void saveProfile(); }} className="border border-line bg-panel p-4 sm:p-6 space-y-4">
				<h2 className="text-base sm:text-lg font-semibold text-ink">
					Profile
				</h2>

				<div>
					<label
						htmlFor="player-display-name"
						className="block text-xs font-medium text-ink-dim mb-1"
					>
						Display name
					</label>
					<input
						id="player-display-name"
						type="text"
						value={editDisplayName}
						onChange={(e) => setEditDisplayName(e.target.value)}
						placeholder="e.g. John Smith"
						className="min-h-11 w-full border border-line bg-raised px-3 py-2 text-sm text-ink placeholder:text-ink-faint focus:outline-hidden focus:ring-2 focus:ring-live"
					/>
				</div>

				<div>
					<div className="mb-1 block text-xs font-medium text-ink-dim">
						Base Rating (0–5, optional)
					</div>
					<StarRating
						value={editSeedSkill === "" ? null : Number(editSeedSkill)}
						onChange={(value) => setEditSeedSkill(String(value))}
						onClear={() => setEditSeedSkill("")}
						disabled={saving}
						label="Base Rating (0–5, optional)"
					/>
					<p className="mt-1 text-xs text-ink-dim">This is separate from the current overall rating.</p>
				</div>

				<fieldset aria-describedby="player-attribute-help" className="min-w-0">
					<legend className="text-sm font-semibold text-ink">Player attributes ({ATTRIBUTE_MIN}–{ATTRIBUTE_MAX})</legend>
					<p id="player-attribute-help" className="mb-3 mt-1 text-xs text-ink-dim">
						Enter whole numbers. Leave shooting, passing or defending blank for automatic values. Leave pace or dribbling blank to use 75.
					</p>
					<div className="grid grid-cols-2 gap-4 sm:grid-cols-3">
						{ATTRIBUTE_FIELDS.map(({ key, code, label, placeholder }) => {
							const stored = user[key];
							const id = `player-${key}`;
							return (
								<div key={key}>
									<label htmlFor={id} className={`mb-1 block text-xs font-medium ${ATTRIBUTE_COLOR[code]}`}>{label}</label>
									<input
										id={id}
										type="number"
										min={ATTRIBUTE_MIN}
										max={ATTRIBUTE_MAX}
										step="1"
										value={editAttributes[key] ?? (stored == null ? "" : toAttributeScale(stored))}
										onChange={(event) => {
											const value = event.target.value;
											setEditAttributes((edits) => ({ ...edits, [key]: value }));
										}}
										placeholder={placeholder}
										className={`min-h-11 w-full border border-line bg-raised px-3 py-2 text-sm tabular-nums placeholder:text-ink-faint focus:outline-hidden focus:ring-2 focus:ring-live ${ATTRIBUTE_COLOR[code]}`}
									/>
								</div>
							);
						})}
					</div>
				</fieldset>

				<div className="grid sm:grid-cols-2 gap-4">
					<div>
						<label
							htmlFor="player-primary"
							className="block text-xs font-medium text-ink-dim mb-1"
						>
							Primary position
						</label>
						<select
							id="player-primary"
							value={editPrimary}
							onChange={(e) => setEditPrimary(e.target.value)}
							className="w-full border border-line bg-raised px-3 py-2 text-sm text-ink focus:outline-hidden focus:ring-2 focus:ring-live"
						>
							<option value="">— unset —</option>
							{SPECIALTIES.map((s) => (
								<option key={s} value={s}>
									{s}
								</option>
							))}
						</select>
					</div>
					<div>
						<label
							htmlFor="player-secondary"
							className="block text-xs font-medium text-ink-dim mb-1"
						>
							Secondary position
						</label>
						<select
							id="player-secondary"
							value={editSecondary}
							onChange={(e) => setEditSecondary(e.target.value)}
							className="w-full border border-line bg-raised px-3 py-2 text-sm text-ink focus:outline-hidden focus:ring-2 focus:ring-live"
						>
							<option value="">— unset —</option>
							{SPECIALTIES.map((s) => (
								<option key={s} value={s}>
									{s}
								</option>
							))}
						</select>
					</div>
				</div>

				<div className="flex items-center justify-between gap-3 flex-wrap">
					<div className="inline-flex items-center gap-2">
						<ToggleSwitch
							enabled={editIsAdmin}
							onChange={() => setEditIsAdmin(!editIsAdmin)}
							ariaLabel="Admin"
						/>
						<span className="text-sm text-ink">Admin</span>
					</div>
					<button
						type="submit"
						disabled={saving}
						className="inline-flex items-center gap-2 bg-ink text-board px-4 py-2.5 text-sm font-bold hover:bg-white/90 disabled:opacity-50 active:scale-[0.98] transition-colors"
					>
						{saving ? (
							<Loader2 className="h-4 w-4 animate-spin" aria-hidden />
						) : null}
						Save
					</button>
				</div>
			</form>

			{/* Access */}
			<section className="border border-line bg-panel p-4 sm:p-6 space-y-4">
				<h2 className="text-base sm:text-lg font-semibold text-ink">
					Access
				</h2>


				{user.has_passkey ? (
					<p className="flex items-center gap-2 text-sm font-medium text-team-a">
						<CheckCircle2 className="h-4 w-4" aria-hidden /> Passkey registered
					</p>
				) : (
					<p className="flex items-center gap-2 text-sm text-ink-dim">
						<XCircle className="h-4 w-4 text-ink-faint" aria-hidden /> No Miootz passkey yet
					</p>
				)}
				{user.is_admin || user.is_guest ? (
					<p className="text-sm text-ink-dim">{user.is_admin ? "Admin recovery is managed on the server." : "Guest accounts use the guest claim link."}</p>
				) : user.has_passkey ? (
					<button type="button" disabled={inviting} onClick={() => void generateRecovery()} className="inline-flex min-h-11 items-center gap-2 border border-line px-4 py-2.5 text-sm font-medium text-ink hover:bg-raised disabled:opacity-50">
						<Mail className="h-4 w-4" aria-hidden /> Create recovery link
					</button>
				) : (
					<button type="button" disabled={inviting} onClick={() => void generateInvite()} className="inline-flex min-h-11 items-center gap-2 border border-line px-4 py-2.5 text-sm font-medium text-ink hover:bg-raised disabled:opacity-50">
						<Mail className="h-4 w-4" aria-hidden /> Create invite link
					</button>
				)}
				{inviteResult && (
					<div className="border border-line bg-raised p-4 space-y-3">
						<p className="text-sm font-medium text-ink">Share this link or QR code.</p>
						<div className="flex flex-wrap items-center gap-3">
							<input readOnly value={welcomeLink} aria-label="Account link" className="min-w-0 flex-1 border border-line bg-panel px-3 py-1.5 text-xs text-ink" onClick={(event) => event.currentTarget.select()} />
							<button type="button" onClick={() => void shareInvite(welcomeLink)} className="inline-flex min-h-11 items-center gap-1.5 border border-line px-3 text-xs text-ink"><Share className="h-3.5 w-3.5" aria-hidden /> Share</button>
							<button type="button" onClick={() => void copyLink(welcomeLink)} className="inline-flex min-h-11 items-center gap-1.5 border border-line px-3 text-xs text-ink"><Copy className="h-3.5 w-3.5" aria-hidden /> Copy</button>
						</div>
						<QRCodeSVG value={welcomeLink} size={120} level="M" />
					</div>
				)}
				<button type="button" onClick={() => void setDisabled(!user.disabled_at)} className="inline-flex min-h-11 items-center gap-2 border border-line px-4 py-2 text-sm text-ink hover:bg-raised">
					{user.disabled_at ? "Enable account" : "Disable account"}
				</button>

				<div className="border-t border-line pt-4">
					<button
						type="button"
						onClick={() => void deletePlayer()}
						className="inline-flex items-center gap-2 border border-danger/40 px-4 py-2.5 text-sm font-medium text-danger hover:bg-danger/10 active:scale-[0.98] transition-colors"
					>
						<Trash2 className="h-4 w-4" aria-hidden />
						Delete player
					</button>
				</div>
			</section>

			{/* Weather Hero global management */}
			<section className="border border-line bg-panel p-4 sm:p-6 space-y-4">
				<h2 className="text-base sm:text-lg font-semibold text-ink">
					Weather Hero awards
				</h2>
				
				{availableAwards !== null ? (
					<div className="space-y-3">
						<p className="text-sm text-ink-dim">
							Available awards: <span className="font-semibold text-ink">{availableAwards}</span>
						</p>
						
						<div className="flex items-center gap-3">
							<button
								type="button"
								disabled={globalAwardBusy || availableAwards <= 0}
								onClick={() => void handleGlobalRemove()}
								className="inline-flex items-center gap-2 border border-line px-4 py-2 text-sm text-ink hover:bg-raised disabled:opacity-50"
							>
								<XCircle className="h-4 w-4" aria-hidden />
								Remove award
							</button>
							
							<button
								type="button"
								disabled={globalAwardBusy}
								onClick={() => void handleGlobalGrant()}
								className="inline-flex items-center gap-2 border border-live/40 px-4 py-2 text-sm text-live hover:bg-live/10 disabled:opacity-50"
							>
								<Trophy className="h-4 w-4" aria-hidden />
								Grant award
							</button>
						</div>
					</div>
				) : (
					<p className="text-sm text-ink-dim">Loading award status…</p>
				)}
			</section>

			{/* Attendance history */}
			<section className="border border-line bg-panel p-4 sm:p-6 space-y-4">
				<h2 className="text-base sm:text-lg font-semibold text-ink">
					Attendance history
				</h2>

				{historyItems.length === 0 ? (
					<p className="text-sm text-ink-dim py-8 text-center">
						No meetups yet.
					</p>
				) : (
					<>
						{/* Desktop table */}
						<div className="hidden sm:block overflow-x-auto">
							<table className="w-full text-sm">
								<thead>
									<tr className="border-b border-line text-left">
										<th className="pb-2 pr-4 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Date</th>
										<th className="pb-2 pr-4 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Meetup</th>
										<th className="pb-2 pr-4 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Status</th>
										<th className="pb-2 pr-4 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Perf</th>
										<th className="pb-2 pr-4 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Rating</th>
										<th className="pb-2 text-2xs font-bold uppercase tracking-[0.14em] text-ink-faint">Weather Hero</th>
									</tr>
								</thead>
								<tbody className="divide-y divide-line">
									{historyItems.map((row) => {
										const meta = STATUS_META[row.status];
										const wh = row.weather_hero ?? { granted: false, used: false, tombstoned: false };
										return (
											<tr
												key={row.meetup_id}
												className="hover:bg-raised transition-colors"
											>
												<td className="py-2.5 pr-4 text-ink-faint tabular-nums whitespace-nowrap">
													{new Date(row.start_time).toLocaleDateString()}
												</td>
												<td className="py-2.5 pr-4 font-medium text-ink">
													{row.location}
												</td>
												<td className="py-2.5 pr-4">
													<span
														className={`inline-flex items-center gap-1.5 text-xs font-medium ${meta.className}`}
													>
														{meta.icon}
														{meta.label}
													</span>
												</td>
												<td className="py-2.5 pr-4 text-ink-dim tabular-nums whitespace-nowrap">
													<span title="Goals · assists · clean sheets at this meetup">
														{row.goals}G · {row.assists}A · {row.cleansheets}C
													</span>
													{row.perf_effect != null && (
														<span
															className="ml-2 text-xs"
															title="Effect on current rating from this meetup's match stats"
														>
															<span className="sr-only">
																Perf effect:{" "}
															</span>
															<SignedDelta value={row.perf_effect} />
														</span>
													)}
												</td>
												<td className="py-2.5 text-ink-dim tabular-nums">
													{row.rating_avg != null
														? row.rating_avg.toFixed(1)
														: "—"}
													{influenceFor(row) != null && (
														<span
															className="ml-2 text-xs"
															title="Effect on current rating"
														>
															<span className="sr-only">
																Rating effect:{" "}
															</span>
															<SignedDelta
																value={influenceFor(row)!}
																digits={1}
															/>
														</span>
													)}
												</td>
												<td className="py-2.5">
													{wh.used ? (
														<span className="text-xs text-ink-faint">Redeemed</span>
													) : wh.tombstoned ? (
														<span className="text-xs text-ink-faint">Removed</span>
													) : wh.granted ? (
														<button
															type="button"
															disabled={awardBusy === row.meetup_id}
															onClick={() => void toggleWeatherHero(row)}
															className="inline-flex items-center gap-1 border border-line px-2 py-1 text-xs text-ink hover:bg-raised disabled:opacity-50"
														>
															<Trophy className="h-3 w-3" aria-hidden /> Remove
														</button>
													) : (
														<button
															type="button"
															disabled={awardBusy === row.meetup_id}
															onClick={() => void toggleWeatherHero(row)}
															className="inline-flex items-center gap-1 border border-live/40 px-2 py-1 text-xs text-live hover:bg-live/10 disabled:opacity-50"
														>
															<Trophy className="h-3 w-3" aria-hidden /> Grant
														</button>
													)}
												</td>
											</tr>
										);
									})}
								</tbody>
							</table>
						</div>

						{/* Mobile stacked rows */}
						<div className="sm:hidden divide-y divide-line">
							{historyItems.map((row) => {
								const meta = STATUS_META[row.status];
								const wh = row.weather_hero ?? { granted: false, used: false, tombstoned: false };
								return (
									<div key={row.meetup_id} className="py-3">
										<div className="flex items-baseline justify-between gap-3">
											<p className="min-w-0 truncate font-medium text-ink text-sm">
												{row.location}
											</p>
											<p className="shrink-0 text-xs text-ink-faint tabular-nums">
												{new Date(row.start_time).toLocaleDateString()}
											</p>
										</div>
										<div className="mt-1.5 flex items-center gap-3">
											<span
												className={`inline-flex items-center gap-1.5 text-xs font-medium ${meta.className}`}
											>
												{meta.icon}
												{meta.label}
											</span>
											<span className="ml-auto text-xs text-ink-dim tabular-nums">
												{row.goals}G · {row.assists}A · {row.cleansheets}C
												{row.perf_effect != null && (
													<span
														className="ml-1.5"
														title="Effect on current rating from this meetup's match stats"
													>
														<span className="sr-only">
															Perf effect:{" "}
														</span>
														<SignedDelta value={row.perf_effect} />
													</span>
												)}
												{row.rating_avg != null &&
													` · ★ ${row.rating_avg.toFixed(1)}`}
												{influenceFor(row) != null && (
													<span
														className="ml-1.5"
														title="Effect on current rating"
													>
														<span className="sr-only">
															Rating effect:{" "}
														</span>
														<SignedDelta
															value={influenceFor(row)!}
															digits={1}
														/>
													</span>
												)}
											</span>
										</div>
										<div className="mt-2">
											{wh.used ? (
												<span className="text-xs text-ink-faint">Weather Hero: redeemed</span>
											) : wh.granted && !wh.tombstoned ? (
												<button
													type="button"
													disabled={awardBusy === row.meetup_id}
													onClick={() => void toggleWeatherHero(row)}
													className="inline-flex items-center gap-1 border border-line px-2 py-1 text-xs text-ink hover:bg-raised disabled:opacity-50"
												>
													<Trophy className="h-3 w-3" aria-hidden /> Remove Weather Hero
												</button>
											) : (
												<button
													type="button"
													disabled={awardBusy === row.meetup_id}
													onClick={() => void toggleWeatherHero(row)}
													className="inline-flex items-center gap-1 border border-live/40 px-2 py-1 text-xs text-live hover:bg-live/10 disabled:opacity-50"
												>
													<Trophy className="h-3 w-3" aria-hidden /> Grant Weather Hero
												</button>
											)}
										</div>
									</div>
								);
							})}
						</div>

						<PaginationControls
							page={historyPage}
							total={history.total}
							pageSize={HISTORY_PAGE_SIZE}
							onPage={setHistoryPage}
						/>
					</>
				)}
			</section>
		</div>
	);
}
