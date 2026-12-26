// Thin client for the Twiggy API. Every call carries the bearer token.
export type Profile = {
  name: string; email: string; city: string; address: string;
  diet: string; budget: number; allergens: string[];
};
export type CartItem = {
  quantity: number; name: string; line_total: number; safe?: boolean; receipt?: string[];
};
export type Cart = {
  restaurant_name?: string; eta_minutes?: number; items: CartItem[];
  total: number; budget?: number; over_budget?: boolean; high_value?: boolean;
};
export type Greeting = {
  meal: string; suggestions: string[]; usual: {dish: string; restaurant: string}[];
};
export type Preview = {
  cart: {restaurant_name: string; items: {quantity: number; name: string; line_total: number}[]; total: number; eta_minutes?: number};
  delivery_address?: string; notes?: string[]; expires_in_seconds?: number;
};
export type PlacedOrder = {order_id: string; restaurant_name: string; total: number; delivery_address?: string};
export type ChatEvent =
  | {type: 'start'; conversation_id: string; phase: string}
  | {type: 'token'; text: string}
  | {type: 'tool_call'; id: string; name: string; args: unknown}
  | {type: 'tool_result'; id: string; ok: boolean; summary?: string; code?: string}
  | {type: 'cart_changed'}
  | {type: 'phase'; phase: string}
  | {type: 'preview'; preview: Preview}
  | {type: 'order'; order: PlacedOrder}
  | {type: 'error'; message: string}
  | {type: 'done'; phase: string};

const KEY = 'tg_token';
export const getToken = () => { try { return localStorage.getItem(KEY); } catch { return null; } };
export const setToken = (t: string | null) => {
  try { t ? localStorage.setItem(KEY, t) : localStorage.removeItem(KEY); } catch { /* private mode */ }
};

export class ApiError extends Error {}

function describe(body: any, status: number): string {
  const e = body?.error;
  if (!e) return `Request failed (${status})`;
  const d = Array.isArray(e.detail) && e.detail.length
    ? ' — ' + e.detail.map((x: any) => `${x.field}: ${x.problem}`).join('; ') : '';
  return (e.message || 'Request failed') + d;
}

export async function api<T = any>(path: string, opts: {method?: string; body?: unknown; token?: string | null} = {}): Promise<T> {
  const token = opts.token === undefined ? getToken() : opts.token;
  const res = await fetch(path, {
    method: opts.method || (opts.body ? 'POST' : 'GET'),
    headers: {
      ...(opts.body ? {'Content-Type': 'application/json'} : {}),
      ...(token ? {Authorization: `Bearer ${token}`} : {}),
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const text = await res.text();
  let json: any = null;
  try { json = text ? JSON.parse(text) : null; } catch { /* not json */ }
  if (!res.ok) throw new ApiError(describe(json, res.status));
  return json as T;
}

// Reads "data: {json}\n\n" frames from a streaming response.
export async function readSSE(res: Response, onEvent: (e: any) => void, signal?: AbortSignal) {
  if (!res.body) return;
  const reader = res.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    if (signal?.aborted) { reader.cancel().catch(() => {}); return; }
    const {done, value} = await reader.read();
    if (done) return;
    buf += dec.decode(value, {stream: true});
    let i: number;
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const frame = buf.slice(0, i); buf = buf.slice(i + 2);
      for (const line of frame.split('\n')) {
        if (!line.startsWith('data:')) continue;
        try { onEvent(JSON.parse(line.slice(5).trim())); } catch { /* skip bad frame */ }
      }
    }
  }
}

export async function streamChat(message: string, conversationId: string | null, onEvent: (e: ChatEvent) => void, signal?: AbortSignal) {
  const res = await fetch('/api/chat', {
    method: 'POST',
    headers: {'Content-Type': 'application/json', Authorization: `Bearer ${getToken()}`},
    body: JSON.stringify({message, conversation_id: conversationId}),
    signal,
  });
  if (!res.ok) {
    let j: any = null; try { j = await res.json(); } catch { /* */ }
    throw new ApiError(describe(j, res.status));
  }
  await readSSE(res, onEvent, signal);
}

export async function trackOrder(id: string, onStatus: (o: {status: string; minutes_remaining?: number}) => void, signal: AbortSignal) {
  const res = await fetch(`/api/orders/${id}/stream`, {headers: {Authorization: `Bearer ${getToken()}`}, signal});
  if (!res.ok) return;
  await readSSE(res, (e) => { if (e.type === 'status' && e.order) onStatus(e.order); }, signal);
}

export const rupees = (n: number) => '₹' + Math.round(n).toLocaleString('en-IN');
export const CITIES = ['Bengaluru', 'Mumbai', 'Delhi', 'Hyderabad', 'Chennai', 'Pune'];
export const DIETS = [['nonveg', 'Non-veg'], ['eggetarian', 'Eggetarian'], ['veg', 'Vegetarian'], ['jain', 'Jain']] as const;
export const ALLERGENS = ['peanut', 'tree_nut', 'dairy', 'gluten', 'egg', 'soy', 'shellfish'];
