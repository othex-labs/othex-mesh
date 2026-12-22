import { othexHandleApiError } from '../apiErrors';

/** Othex bot command center: types and calls for /api/othex/bot/*. */

export const BOT_API = './api/othex/bot';

/** Built-in command names (the server's registry is the full list). */
export type CommandName = string;

export interface ChannelRule {
  enabled: boolean;
  limit_seconds: number | null;
}

export interface BotLimits {
  global_seconds: number;
  per_user_seconds: number;
  per_channel_seconds: number;
  tx_spacing_seconds: number;
  tx_delay_ms: number;
  cooldown_queue_seconds: number;
  llm_user_daily: number;
  llm_global_daily: number;
}

export interface BotSettings {
  enabled: boolean;
  dm_enabled: boolean;
  dm_open: boolean;
  commands: Record<CommandName, boolean>;
  channels: Record<string, ChannelRule>;
  dm_allow: string[];
  name_allow_enabled: boolean;
  name_allow: string[];
  ban_keys: string[];
  ban_names: string[];
  admins: string[];
  limits: BotLimits;
  quiet: { enabled: boolean; start: string; end: string };
  timezone: string;
  llm: {
    model: string;
    max_tokens: number;
    /** Longest ask answer in characters (40 to 400, default 135). */
    answer_max_chars: number;
    timeout_seconds: number;
    price_in_per_m: number;
    price_out_per_m: number;
    disable_thinking: boolean;
    /** Named in the ask prompt as the operator ("" = unnamed). */
    operator_name: string;
  };
  weather_units: 'imperial' | 'metric';
  private_channel: { name: string; key_hex: string };
  max_age_seconds: number;
  onboarding: { text: string; first_contact: boolean };
  /** Name at the start of help and usage replies (1 to 20 characters, no colon). */
  label: string;
  /** Earlier labels, kept by the server so replies under them stay ignored. */
  old_labels: string[];
  paused: boolean;
  paused_until: number;
}

/** "Test model": one no-transmit call; OK or the provider's error message. */
export interface TestModelResult {
  model: string;
  ok: boolean;
  message: string;
  reply: string;
  tokens_in: number;
  tokens_out: number;
}

export interface CommandInfo {
  name: string;
  usage: string;
  help: string;
  who: 'all' | 'admin';
  budget: number;
  default_on: boolean;
  aliases: string[];
  dm_only: boolean;
  needs_prefix: boolean;
  /** The switch that turns this command on and off, when it is not its own (the games). */
  group?: string | null;
}

export interface BotStatus {
  read_only: boolean;
  bots_disabled: string | null;
  radio_name: string | null;
  llm_url: string;
  // The key path is operator config (env only); the UI sees only whether it is set.
  key_file: { status: 'found' | 'missing'; source: 'env' | 'none'; env_name: string };
  limits: { max_bytes: number; max_parts: number };
  private_channel: {
    name: string;
    key_hex: string;
    link: string;
    qr: string | null;
    qr_note: string;
  };
  will_reply: boolean;
  revision?: string;
  protect_radio?: boolean;
  channels_off_radio?: string[];
  /** The profile's other radios: they may message the bot even with DMs off. */
  own_radios?: number;
  paused?: { active: boolean; until: number; reason: string };
  quiet?: { active: boolean; next_change_at: number | null; next_quiet: boolean | null };
  server_timezone?: string;
  now?: number;
  commands?: CommandInfo[];
}

export interface SettingsResponse {
  settings: BotSettings;
  status: BotStatus;
}

export interface LlmMeta {
  ok: boolean;
  error: string | null;
  tokens_in: number;
  tokens_out: number;
  cost: number;
  /** Lookups for this ask, in order (web_search, scores, ...). */
  lookup?: string[];
  /** "lookup" when the model failed and the best lookup result was sent. */
  fallback?: string;
  /** "rejected" when the model refused tools and only the pre-search was used. */
  tools?: string;
}

export type LogKind = 'answered' | 'skipped' | 'failed' | 'test' | 'queued';

export interface LogEntry {
  id: number;
  at: number;
  test: boolean;
  where: string;
  /** Short non-reversible id of the channel (never its key); null for a DM. */
  channel_id: string | null;
  sender: string | null;
  sender_key: string | null;
  text: string;
  command: string | null;
  decision: string;
  reason: string;
  note: string;
  parts: number;
  llm: LlmMeta | null;
  kind?: LogKind;
  rule?: string;
  limit?: string;
  reply?: string;
  bytes?: number[];
  /** Lookups an ask made (empty for other commands). */
  lookup?: string[];
}

export interface LogResponse {
  entries: LogEntry[];
  now?: number;
  kinds?: LogKind[];
}

export interface DayTotals {
  day: string;
  triggers: number;
  replies: number;
  llm_calls: number;
  tokens_in: number;
  tokens_out: number;
  cost: number;
  answered?: number;
  skipped?: number;
  failed?: number;
}

export interface DayOutcomes {
  day: string;
  heard: number;
  answered: number;
  skipped: number;
  failed: number;
}

export interface TotalsResponse {
  today: DayTotals;
  days: DayTotals[];
  outcomes?: DayOutcomes[];
  price_note: string;
}

export interface CommandStat extends CommandInfo {
  on: boolean;
  today: { heard: number; answered: number; skipped: number; failed: number };
}

export interface CommandsResponse {
  day: string;
  commands: CommandStat[];
  days: DayOutcomes[];
}

export interface TestRequest {
  text: string;
  sender: string;
  sender_key?: string;
  channel: string;
  use_llm: boolean;
  hops?: number | null;
  snr?: number | null;
  /** Unsaved settings: run against them for this one test (never saved or sent). */
  settings?: Partial<BotSettings>;
}

export interface TestResult {
  decision: string;
  reason: string;
  command: string | null;
  reply: string;
  parts: { text: string; bytes: number }[];
  prefix_bytes: number;
  llm: LlmMeta | null;
  would_transmit: boolean;
  where?: string;
  rule?: string;
  limit?: string;
  note?: string;
  config?: 'draft' | 'saved';
}

export interface MeshChannel {
  key: string;
  name: string;
  is_hashtag: boolean;
}

export interface MeshContact {
  public_key: string;
  name: string | null;
  type: number;
  last_seen: number | null;
}

export interface ConflictField {
  path: string;
  base: unknown;
  mine: unknown;
  theirs: unknown;
}

export interface ConflictDetail {
  conflict: true;
  message: string;
  revision: string;
  settings: BotSettings;
  status: BotStatus;
  conflicts: ConflictField[];
}

/** Error with the HTTP status (and the raw detail), so the page can explain it calmly. */
export class BotApiError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export function isConflict(err: unknown): err is BotApiError & { detail: ConflictDetail } {
  return (
    err instanceof BotApiError &&
    err.status === 409 &&
    typeof err.detail === 'object' &&
    err.detail !== null &&
    (err.detail as { conflict?: unknown }).conflict === true
  );
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const hasBody = init?.body !== undefined;
  const res = await fetch(url, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(hasBody && { 'Content-Type': 'application/json' }),
      ...init?.headers,
    },
  });
  if (!res.ok) {
    const raw = await res.text();
    let message = raw || res.statusText;
    let detail: unknown = undefined;
    try {
      const parsed = JSON.parse(raw) as { detail?: unknown };
      detail = parsed.detail;
      if (typeof parsed.detail === 'string') message = parsed.detail;
      else if (parsed.detail && typeof parsed.detail === 'object') {
        const m = (parsed.detail as { message?: unknown }).message;
        if (typeof m === 'string') message = m;
      }
    } catch {
      // not JSON
    }
    // A settings conflict is ours to show (compare dialog), not a read-only toast.
    const conflict =
      res.status === 409 &&
      typeof detail === 'object' &&
      detail !== null &&
      (detail as { conflict?: unknown }).conflict === true;
    if (!conflict) othexHandleApiError(res.status, message);
    throw new BotApiError(res.status, message, detail);
  }
  return (await res.json()) as T;
}

export interface LogQuery {
  after?: number;
  before?: number;
  limit?: number;
  kinds?: LogKind[];
}

function logUrl(q: LogQuery): string {
  const p = new URLSearchParams();
  p.set('after', String(q.after ?? 0));
  if (q.before) p.set('before', String(q.before));
  if (q.limit) p.set('limit', String(q.limit));
  if (q.kinds && q.kinds.length) p.set('kind', q.kinds.join(','));
  return `${BOT_API}/log?${p.toString()}`;
}

export const botApi = {
  getSettings: () => call<SettingsResponse>(`${BOT_API}/settings`),
  patchSettings: (patch: Record<string, unknown>) =>
    call<SettingsResponse>(`${BOT_API}/settings`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    }),
  generateKey: (name?: string) =>
    call<SettingsResponse>(`${BOT_API}/private-channel/generate`, {
      method: 'POST',
      body: JSON.stringify(name ? { name } : {}),
    }),
  getLog: (q: LogQuery | number = {}) =>
    call<LogResponse>(logUrl(typeof q === 'number' ? { after: q } : q)),
  getTotals: (days = 7) => call<TotalsResponse>(`${BOT_API}/totals?days=${days}`),
  getCommands: (days = 7) => call<CommandsResponse>(`${BOT_API}/commands?days=${days}`),
  testModel: (model: string) =>
    call<TestModelResult>(`${BOT_API}/test-model`, {
      method: 'POST',
      body: JSON.stringify({ model }),
    }),
  test: (body: TestRequest) =>
    call<TestResult>(`${BOT_API}/test`, { method: 'POST', body: JSON.stringify(body) }),
  getChannels: () => call<MeshChannel[]>('./api/channels'),
  getContacts: () => call<MeshContact[]>('./api/contacts?limit=1000&offset=0'),
};

/** Plain-language message for an API error. */
export function friendlyError(err: unknown): string {
  if (isConflict(err)) {
    return 'These settings were changed somewhere else since you opened them. Compare and pick.';
  }
  if (err instanceof BotApiError && err.status === 409) {
    return 'The radio is connected listen-only right now, so that is switched off. Nothing was sent.';
  }
  if (err instanceof Error && err.message) return err.message;
  return 'Something went wrong. Please try again.';
}

/** Split a textarea into clean list entries (one per line or comma). */
export function parseList(text: string): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of text.split(/[\n,]/)) {
    const item = raw.trim();
    if (item && !seen.has(item.toLowerCase())) {
      seen.add(item.toLowerCase());
      out.push(item);
    }
  }
  return out;
}

const DECISION_LABELS: Record<string, string> = {
  replied: 'Replied',
  queued: 'Queued',
  'rate-limited': 'Rate-limited',
  banned: 'Banned',
  quiet: 'Quiet hours',
  disabled: 'Off',
  'read-only': 'Listen only',
  denied: 'Not allowed',
  stale: 'Too old',
  error: 'Error',
  ignored: 'Not a command',
};

export function decisionLabel(decision: string): string {
  return DECISION_LABELS[decision] ?? decision;
}

/** Why the bot will not answer right now (null when it will). */
export function offReason(s: BotSettings, st: BotStatus): string | null {
  if (st.bots_disabled === 'env')
    return 'Bots are switched off on the server (MESHCORE_DISABLE_BOTS).';
  if (st.bots_disabled) return 'Bots are switched off until the server restarts.';
  if (st.read_only) return 'The radio is listen-only, so the bot will not send anything.';
  if (!s.enabled) return 'The master switch is off. The bot logs commands but never answers.';
  if (st.paused?.active) return 'The bot is paused by an admin.';
  return null;
}
