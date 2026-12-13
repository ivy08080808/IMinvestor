// App shell: hash router, navigation by role, status bar.
import { createApp, ref, computed, onMounted, onUnmounted } from './vue.js';
import { auth } from './store.js';
import { StatusBar, TableScroll } from './components.js';
import {
  LoginPage, MarketPage, SecurityPage, WatchlistPage, OrdersPage, TradesPage, PortfolioPage,
} from './pages/user.js';
import {
  AdminSecuritiesPage, AdminCalendarPage, AdminUsersPage, AdminStatsPage, AdminOverdueOrdersPage,
} from './pages/admin.js';

// path pattern -> { component, role } ; role: null = public, 'User', 'Admin', 'any'
const ROUTES = [
  { path: '/login', component: LoginPage, role: null },
  { path: '/market', component: MarketPage, role: 'any' },
  { path: '/security/:id', component: SecurityPage, role: 'any' },
  { path: '/watchlist', component: WatchlistPage, role: 'User' },
  { path: '/orders', component: OrdersPage, role: 'User' },
  { path: '/trades', component: TradesPage, role: 'User' },
  { path: '/portfolio', component: PortfolioPage, role: 'User' },
  { path: '/admin/securities', component: AdminSecuritiesPage, role: 'Admin' },
  { path: '/admin/calendar', component: AdminCalendarPage, role: 'Admin' },
  { path: '/admin/users', component: AdminUsersPage, role: 'Admin' },
  { path: '/admin/stats', component: AdminStatsPage, role: 'Admin' },
  { path: '/admin/settlement', component: AdminOverdueOrdersPage, role: 'Admin' },
];

const NAV = {
  User: [['#/market', '行情'], ['#/watchlist', '自選股'], ['#/portfolio', '庫存'], ['#/orders', '委託'], ['#/trades', '成交／資金']],
  Admin: [['#/market', '行情'], ['#/admin/securities', '證券'], ['#/admin/calendar', '交易日曆'],
          ['#/admin/users', '使用者'], ['#/admin/stats', '統計'], ['#/admin/settlement', '逾時委託']],
};

function match(hashPath) {
  for (const r of ROUTES) {
    const keys = [];
    const re = new RegExp('^' + r.path.replace(/:(\w+)/g, (_, k) => { keys.push(k); return '([^/]+)'; }) + '$');
    const m = hashPath.match(re);
    if (m) return { route: r, params: Object.fromEntries(keys.map((k, i) => [k, decodeURIComponent(m[i + 1])])) };
  }
  return null;
}

const App = {
  components: { StatusBar },
  setup() {
    const path = ref(location.hash.slice(1) || '/market');
    const onHash = () => { path.value = location.hash.slice(1) || '/market'; };
    onMounted(() => window.addEventListener('hashchange', onHash));
    onUnmounted(() => window.removeEventListener('hashchange', onHash));

    const current = computed(() => {
      const [hashPath, query] = path.value.split('?');
      const m = match(hashPath) || match('/market');
      const role = m.route.role;
      if (role && !auth.isLoggedIn) return match('/login');
      if (role === 'User' && auth.isAdmin) return match('/admin/securities');
      if (role === 'Admin' && !auth.isAdmin) return match('/market');
      if (m.route.component === SecurityPage) {
        m.params.name = new URLSearchParams(query).get('name') || undefined;
      }
      return m;
    });
    const nav = computed(() => auth.user ? NAV[auth.user.role] || [] : []);
    const activeHref = computed(() => current.value.route.component === SecurityPage
      ? '#/market' : '#' + current.value.route.path);
    function logout() { auth.logout(); location.hash = '#/login'; }
    return { current, nav, activeHref, auth, logout, path };
  },
  template: `
    <div :class="['app-shell', { 'is-signed-in': auth.user }]">
      <a href="#main-content" class="skip-link" @click.prevent="$refs.main.focus()">跳至主要內容</a>
      <div class="sidebar">
        <a class="brand" :href="auth.user ? '#/market' : '#/login'">
          <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
          <span>IMinvestor</span>
        </a>
        <nav v-if="auth.user" class="navigation" aria-label="主要導覽">
          <a v-for="[href, label] in nav" :key="href" :href="href"
            :class="{ active: activeHref === href }"
            :aria-current="activeHref === href ? 'page' : null">{{ label }}</a>
        </nav>
        <div v-if="auth.user" class="user">
          <div class="user-identity">
            <strong>{{ auth.user.user_name }}</strong>
            <small>{{ auth.isAdmin ? '管理員' : '投資人' }}</small>
          </div>
          <button class="button-quiet" @click="logout">登出</button>
        </div>
      </div>
      <div class="workspace">
        <header class="topbar">
          <StatusBar :show-account="current.route.path !== '/market'" />
        </header>
        <main id="main-content" ref="main" tabindex="-1">
          <component :is="current.route.component" v-bind="current.params" :key="path" />
        </main>
      </div>
    </div>`,
};

createApp(App).component('TableScroll', TableScroll).mount('#app');
