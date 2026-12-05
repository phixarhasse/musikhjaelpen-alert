export type Tier = {
  id: string;
  name: string;
  min_amount: number;
  gifs: string[];
  gif_order: "cycle" | "random";
  sound: string | null;
  volume: number;
  text: string;
  text_hidden_amount: string;
  duration_seconds: number;
  hue_effect: "none" | "flash_green" | "rainbow";
  twitch_message: string;
};

export type Settings = {
  moneybox: string;
  poll_interval_seconds: number;
  cooldown_seconds: number;
  alerts_paused: boolean;
  anonymous_name: string;
  tiers: Tier[];
  overlay: { text_color: string; font_size_px: number; font_family: string };
  twitch: { enabled: boolean; channel: string; nick: string; token: string };
  hue: { enabled: boolean; bridge_ip: string; app_key: string; restore_effect: string };
};

export type AlertRow = {
  id: number;
  created_at: number;
  status: string;
  name: string | null;
  amount: number | null;
  total: number | null;
  is_test: boolean;
  played_at: number | null;
};

export type SinkStatus = { enabled: boolean; ok: boolean; message: string };

export type Status = {
  version: string;
  paused: boolean;
  overlays: number;
  poller: {
    state: "idle" | "ok" | "error";
    title: string | null;
    amount: number | null;
    goal: number | null;
    donation_count: number | null;
    last_ok_at: number | null;
    last_change_at: number | null;
    last_error: string | null;
    consecutive_errors: number;
    detected_total: number;
  };
  current: { id: number; text: string; name: string; amount: number | null; tier: string } | null;
  queue: AlertRow[];
  history: AlertRow[];
  sinks: Record<string, SinkStatus>;
};

export type MediaFile = { name: string; kind: "gifs" | "sounds" | "fonts"; size: number; url: string };
export type Media = { gifs: MediaFile[]; sounds: MediaFile[]; fonts: MediaFile[] };

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  const init: RequestInit = { method };
  if (body instanceof FormData) {
    init.body = body;
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers = { "Content-Type": "application/json" };
  }
  const response = await fetch(url, init);
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") detail = data.detail;
      else if (Array.isArray(data.detail) && typeof data.detail[0]?.msg === "string") detail = data.detail[0].msg;
    } catch {
      /* not JSON */
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

export const api = {
  status: () => request<Status>("GET", "/api/status"),
  settings: () => request<Settings>("GET", "/api/settings"),
  saveSettings: (s: Settings) => request<Settings>("PUT", "/api/settings", s),
  checkMoneybox: (moneybox: string) =>
    request<{ title: string; amount: number | null; donation_count: number | null }>(
      "POST", "/api/moneybox/check", { moneybox },
    ),
  resetMoneybox: () =>
    request<{ title: string; deleted: number }>("POST", "/api/moneybox/reset"),
  logs: (after: number) => request<{ lines: string[]; last: number }>("GET", `/api/logs?after=${after}`),
  testAlert: (name: string | null, amount: number | null) => request("POST", "/api/alerts/test", { name, amount }),
  skip: () => request("POST", "/api/alerts/skip"),
  clear: () => request<{ cleared: number }>("POST", "/api/alerts/clear"),
  pause: (paused: boolean) => request("POST", "/api/alerts/pause", { paused }),
  replay: (id: number) => request("POST", `/api/alerts/${id}/replay`),
  media: () => request<Media>("GET", "/api/media"),
  upload: (kind: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<MediaFile>("POST", `/api/media/${kind}`, form);
  },
  deleteMedia: (kind: string, name: string) =>
    request("DELETE", `/api/media/${kind}/${encodeURIComponent(name)}`),
  twitchTest: () => request("POST", "/api/twitch/test"),
  hueDiscover: () => request<{ bridges: string[] }>("POST", "/api/hue/discover"),
  huePair: (bridge_ip: string) => request("POST", "/api/hue/pair", { bridge_ip }),
  hueTest: (effect: string) => request("POST", "/api/hue/test", { effect }),
};

export const formatKr = (n: number | null | undefined) =>
  n === null || n === undefined ? "?" : n.toLocaleString("sv-SE");
