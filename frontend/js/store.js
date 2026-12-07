// Global reactive state: login session and the latest market status.
import { reactive } from './vue.js';

const KEY = 'iminvestor.session';

// A legacy shared session cannot be assigned to a specific tab.
try { localStorage.removeItem(KEY); } catch { /* storage unavailable */ }

function load() {
  try { return JSON.parse(sessionStorage.getItem(KEY)) || {}; } catch { return {}; }
}

const session = load();

export const auth = reactive({
  token: session.token || null,
  user: session.user || null,
  get isLoggedIn() { return !!this.token; },
  get isAdmin() { return this.user && this.user.role === 'Admin'; },
  login({ access_token, user }) {
    this.token = access_token;
    this.user = user;
    market.account = null;
    try { sessionStorage.setItem(KEY, JSON.stringify({ token: access_token, user })); } catch { /* storage unavailable */ }
  },
  logout() {
    this.token = null;
    this.user = null;
    market.account = null;   // don't leak the previous user's cash into the next session
    try { sessionStorage.removeItem(KEY); } catch { /* storage unavailable */ }
  },
});

// Updated by the status bar every POLL_MS; pages may read it (e.g. order panel).
export const market = reactive({ status: null, account: null, tick: 0, refreshRequest: 0 });
