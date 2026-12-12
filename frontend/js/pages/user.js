// User (一般使用者) pages. Owner: 模組 D (UI) — data comes from the API only.
import { ref, computed, watch } from '../vue.js';
import { api } from '../api.js';
import { auth, market } from '../store.js';
import { useLoader, usePagedLoader } from '../useLoader.js';
import { ErrorBox, MarketSummary, OrderPanel } from '../components.js';
import { ORDER_STATUS, SIDE } from '../constants.js';
import { money, price, pct, signed, trendClass, dt, isoDate } from '../format.js';

const fmt = { money, price, pct, signed, trendClass, dt };

export const LoginPage = {
  components: { ErrorBox },
  setup() {
    const emptyForm = () => ({ user_name: '', email: '', password: '' });
    const mode = ref('login');
    const form = ref(emptyForm());
    const error = ref(null);
    const message = ref('');
    const submitting = ref(false);

    function switchMode(nextMode) {
      if (mode.value === nextMode) return;
      mode.value = nextMode;
      form.value = emptyForm();
      error.value = null;
      message.value = '';
    }

    async function submit() {
      if (submitting.value) return;
      submitting.value = true;
      error.value = null;
      message.value = '';
      try {
        if (mode.value === 'register') {
          await api.register(form.value);
          switchMode('login');
          message.value = '註冊成功，請登入。';
          return;
        }
        const res = await api.login({ user_name: form.value.user_name, password: form.value.password });
        auth.login(res);
        location.hash = res.user.role === 'Admin' ? '#/admin/securities' : '#/market';
      } catch (e) {
        error.value = e;
      } finally {
        submitting.value = false;
      }
    }
    return { mode, form, error, message, submitting, switchMode, submit };
  },
  template: `
    <div class="login-layout">
      <section class="login-intro">
        <h1>台股模擬交易</h1>
        <p>用虛擬資金練習限價委託，依臺灣證券交易所的每日行情模擬成交。</p>
      </section>
      <section class="card login-card" aria-labelledby="account-form-title">
        <h2 id="account-form-title">{{ mode === 'login' ? '登入帳戶' : '建立帳戶' }}</h2>
        <div class="tabs" aria-label="帳戶操作">
          <button :class="{active: mode==='login'}" :aria-pressed="mode==='login'" :disabled="submitting" @click="switchMode('login')">登入</button>
          <button :class="{active: mode==='register'}" :aria-pressed="mode==='register'" :disabled="submitting" @click="switchMode('register')">註冊</button>
        </div>
        <form :key="mode" @submit.prevent="submit" class="stack">
          <label>使用者名稱 <input v-model="form.user_name" autocomplete="username" required maxlength="20"></label>
          <label v-if="mode==='register'">信箱 <input v-model="form.email" type="email" autocomplete="email" required maxlength="50"></label>
          <label>密碼 <input v-model="form.password" type="password" :autocomplete="mode === 'login' ? 'current-password' : 'new-password'" required minlength="6"></label>
          <button type="submit" :disabled="submitting">{{ mode==='login' ? '登入' : '註冊並取得 1,000,000 元虛擬資金' }}</button>
        </form>
        <p v-if="message" class="ok" role="status">{{ message }}</p>
        <ErrorBox :error="error" />
      </section>
    </div>`,
};

function securityHref(id, name) {
  const query = name ? '?' + new URLSearchParams({ name }) : '';
  return '#/security/' + encodeURIComponent(id) + query;
}

const QuoteTable = {
  props: {
    rows: Array,
    removable: Boolean,
    resetKey: Object,
    emptyMessage: { type: String, default: '沒有資料' },
  },
  emits: ['remove'],
  setup() { return { securityHref, ...fmt }; },
  template: `
    <TableScroll v-if="rows?.length" :rows="rows" :reset-key="resetKey"
      :label="removable ? '自選股行情' : '股票行情'" v-slot="{ rows: pageRows }">
      <table>
        <thead><tr><th>代號</th><th>名稱</th><th>收盤</th><th>幅度</th><th>漲跌</th><th>日期</th>
          <th>昨收(參考價)</th><th>開盤</th><th>最高</th><th>最低</th><th>成交量</th>
          <th v-if="removable" aria-label="管理自選股"></th></tr></thead>
        <tbody>
          <tr v-for="r in pageRows" :key="r.security_id">
            <td><a :href="securityHref(r.security_id, r.security_name)">{{ r.security_id }}</a></td>
            <td>{{ r.security_name }}</td>
            <td class="table-price">{{ price(r.close_price) }}</td>
            <td :class="trendClass(r.change)">{{ pct(r.change_pct) }}</td>
            <td :class="trendClass(r.change)">{{ signed(r.change) }}</td>
            <td>{{ r.trade_date || '—' }}</td>
            <td>{{ price(r.prev_close) }}</td>
            <td>{{ price(r.open_price) }}</td><td>{{ price(r.high_price) }}</td><td>{{ price(r.low_price) }}</td>
            <td>{{ money(r.volume) }}</td>
            <td v-if="removable"><button class="link" @click="$emit('remove', r.security_id)">移除</button></td>
          </tr>
        </tbody>
      </table>
    </TableScroll>
    <p v-else class="empty-state" role="status">{{ emptyMessage }}</p>`,
};

export const MarketPage = {
  components: { ErrorBox, MarketSummary, QuoteTable },
  setup() {
    const q = ref('');
    const { data: result, error, loading, reload } = useLoader(async (query = '') => {
      if (!query) return { query, rows: await api.topVolume() };
      const securities = await api.searchSecurities(query);
      const rows = securities.length ? await api.quotes(securities.map(s => s.security_id)) : [];
      return { query, rows };
    });
    function search() {
      if (loading.value) return;
      return reload(q.value.trim());
    }
    function resetSearch() {
      q.value = '';
      return search();
    }
    return { q, result, error, loading, search, resetSearch, auth };
  },
  template: `
    <div>
      <section class="market-hero" aria-labelledby="market-title">
        <h1 id="market-title">行情查詢</h1>
        <p>查詢台股與 ETF 的最新交易日行情。</p>
        <form class="market-search" role="search" @submit.prevent="search">
          <input v-model="q" type="search" aria-label="股票代號或名稱" placeholder="輸入股票代號或名稱，例如 2330">
          <button type="submit" :disabled="loading">搜尋</button>
        </form>
      </section>
      <MarketSummary v-if="auth.user?.role === 'User'" />
      <section class="card market-results" aria-labelledby="quote-results-title">
        <div class="results-heading">
          <h2 id="quote-results-title">{{ result?.query ? '搜尋結果' : '成交量前 10 名' }}</h2>
          <button v-if="result?.query" class="button-quiet" :disabled="loading" @click="resetSearch">回到前 10 名</button>
        </div>
        <ErrorBox :error="error" />
        <p v-if="loading" class="market-loading" role="status">載入行情中…</p>
        <QuoteTable v-if="result" :rows="result.rows" :reset-key="result"
          :empty-message="result.query ? '找不到符合條件的證券。' : '目前沒有可顯示的行情。'" />
      </section>
      <p class="market-note">漲跌以昨收（參考價）為基準。行情於每個交易日 15:00 自動更新。</p>
    </div>`,
};

export const SecurityPage = {
  components: { ErrorBox, OrderPanel },
  props: { id: String, name: String },
  setup(props) {
    const quote = useLoader(() => api.quote(props.id));
    const securityName = computed(() => props.name || quote.data.value?.security_name);
    const today = new Date();
    const from = ref(isoDate(new Date(today.getTime() - 90 * 864e5)));
    const to = ref(isoDate(today));
    const history = useLoader(async () => {
      const start = from.value;
      const end = to.value;
      return { rows: await api.history(props.id, start, end), range: start + '/' + end };
    });
    const watchMsg = ref(''); const watchErr = ref(null);
    async function addWatch() {
      watchErr.value = null;
      try { await api.addWatch(props.id); watchMsg.value = '已加入自選股'; } catch (e) { watchErr.value = e; }
    }
    return { quote, securityName, history, from, to, addWatch, watchMsg, watchErr, isUser: computed(() => !auth.isAdmin), ...fmt };
  },
  template: `
    <div>
      <a class="back-link" href="#/market">← 行情查詢</a>
      <div class="security-heading">
        <h1 class="security-title">
          <template v-if="securityName">
            {{ securityName }} <span class="symbol-tag">{{ id }}</span>
          </template>
          <template v-else>{{ id }}</template>
        </h1>
        <div v-if="isUser">
          <button class="small" @click="addWatch">＋自選股</button>
          <span v-if="watchMsg" class="ok small-text" role="status">✓ {{ watchMsg }}</span>
        </div>
      </div>
      <ErrorBox :error="quote.error.value" /><ErrorBox :error="watchErr" />
      <div :class="{ 'trade-layout': isUser }">
        <section class="card" v-if="quote.data.value" aria-labelledby="latest-quote-title">
          <h2 id="latest-quote-title">最新收盤 <small class="muted small-text">{{ quote.data.value.trade_date }}</small></h2>
          <div class="quote-price">
            <b>{{ price(quote.data.value.close_price) }}</b>
            <span :class="trendClass(quote.data.value.change)">{{ signed(quote.data.value.change) }} ({{ pct(quote.data.value.change_pct) }})</span>
          </div>
          <dl class="quote-facts">
            <div><dt>昨收</dt><dd>{{ price(quote.data.value.prev_close) }}</dd></div>
            <div><dt>開盤</dt><dd>{{ price(quote.data.value.open_price) }}</dd></div>
            <div><dt>最高</dt><dd>{{ price(quote.data.value.high_price) }}</dd></div>
            <div><dt>最低</dt><dd>{{ price(quote.data.value.low_price) }}</dd></div>
          </dl>
        </section>
        <OrderPanel v-if="isUser" :security-id="id" />
        <section class="card history-card" aria-labelledby="price-history-title">
          <h2 id="price-history-title">歷史行情</h2>
          <form class="form-row" @submit.prevent="history.reload()">
            <label>從 <input type="date" v-model="from"></label><label>到 <input type="date" v-model="to"></label>
            <button type="submit">查詢</button>
          </form>
          <ErrorBox :error="history.error.value" />
          <TableScroll v-if="history.data.value?.rows.length" label="歷史行情表"
            :rows="history.data.value.rows" :reset-key="history.data.value.range" v-slot="{ rows }">
            <table>
              <thead><tr><th>日期</th><th>昨收(參考價)</th><th>開盤</th><th>最高</th><th>最低</th><th>收盤</th><th>漲跌</th><th>幅度</th><th>成交量</th></tr></thead>
              <tbody><tr v-for="b in rows" :key="b.trade_date">
                <td>{{ b.trade_date }}</td><td>{{ price(b.prev_close) }}</td><td>{{ price(b.open_price) }}</td><td>{{ price(b.high_price) }}</td>
                <td>{{ price(b.low_price) }}</td><td>{{ price(b.close_price) }}</td>
                <td :class="trendClass(b.change)">{{ signed(b.change) }}</td><td :class="trendClass(b.change)">{{ pct(b.change_pct) }}</td>
                <td>{{ money(b.volume) }}</td></tr></tbody>
            </table>
          </TableScroll>
          <p v-else-if="history.data.value" class="empty-state" role="status">期間內沒有行情。</p>
        </section>
      </div>
    </div>`,
};

export const WatchlistPage = {
  components: { ErrorBox, QuoteTable },
  setup() {
    const list = useLoader(() => api.watchlist());
    const error = ref(null);
    async function remove(id) {
      try { await api.removeWatch(id); list.reload(); } catch (e) { error.value = e; }
    }
    return { list, remove, error };
  },
  template: `
    <div><h1>自選股</h1>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <QuoteTable :rows="list.data.value || []" removable @remove="remove" />
    </div>`,
};

const HistoryDateFilter = {
  props: { dateLabel: { type: String, required: true }, loading: Boolean },
  emits: ['search'],
  setup(_, { emit }) {
    const from = ref('');
    const to = ref('');
    function search() {
      emit('search', { from: from.value, to: to.value });
    }
    function clear() {
      from.value = '';
      to.value = '';
      search();
    }
    return { from, to, search, clear };
  },
  template: `
    <form class="form-row" :aria-label="dateLabel + '查詢'" @submit.prevent="search">
      <slot />
      <label>{{ dateLabel }}起日 <input type="date" v-model="from" :max="to || null"></label>
      <label>{{ dateLabel }}迄日 <input type="date" v-model="to" :min="from || null"></label>
      <button type="submit" :disabled="loading">查詢</button>
      <button v-if="from || to" type="button" class="button-quiet" :disabled="loading" @click="clear">清除日期</button>
    </form>`,
};

const EXPIRY_MESSAGES = {
  ACCOUNT_FROZEN: '結算時帳戶已凍結',
  SECURITY_DISABLED: '結算時證券已停用',
  NO_DAILY_PRICE: '該證券當日無行情',
  SETTLEMENT_ERROR: '結算處理失敗',
};

function expiryReason(order) {
  if (order.status !== '已失效') return '—';
  if (order.expiry_reason === 'PRICE_NOT_MET') {
    return order.side === SIDE.BUY ? '買價未高於當日最低價' : '賣價未低於當日最高價';
  }
  return EXPIRY_MESSAGES[order.expiry_reason] ?? '未記錄原因';
}

export const OrdersPage = {
  components: { ErrorBox, HistoryDateFilter },
  setup() {
    const status = ref('');
    const dates = ref({});
    const list = usePagedLoader((limit, offset, { status, dates }) => api.orders(status, limit, offset, dates), {});
    const error = ref(null);
    function search(range) {
      dates.value = range;
      return list.search({ status: status.value, dates: range });
    }
    async function cancel(o) {
      error.value = null;
      try {
        await api.cancelOrder(o.order_uid);
        market.refreshRequest += 1;
      } catch (e) { error.value = e; }
      await list.refresh();
    }
    watch(status, filter => list.search({ status: filter, dates: dates.value }));
    watch(() => market.tick, () => list.refresh());   // see settlement results / other window
    return { status, list, cancel, search, error, ORDER_STATUS, expiryReason, ...fmt };
  },
  template: `
    <div><h1>委託紀錄</h1>
      <HistoryDateFilter date-label="送出日期" :loading="list.loading.value" @search="search">
        <label>委託狀態 <select v-model="status" aria-label="委託狀態"><option value="">全部狀態</option>
          <option v-for="s in ORDER_STATUS" :key="s" :value="s">{{ s }}</option></select></label>
      </HistoryDateFilter>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <TableScroll v-if="list.data.value" label="委託紀錄表" :remote-page="list.data.value"
        :loading="list.loading.value" @change-page="list.goTo" v-slot="{ rows }">
        <table><thead><tr><th>證券</th><th>買賣</th><th>價格</th><th>股數</th>
          <th>送出時間</th><th>歸屬日</th><th>狀態</th><th>失效原因</th><th></th></tr></thead>
          <tbody><tr v-for="o in rows" :key="o.order_uid">
            <td>{{ o.security_id }} {{ o.security_name }}</td><td>{{ o.side }}</td>
            <td>{{ price(o.price) }}</td><td>{{ money(o.quantity) }}</td><td>{{ dt(o.submit_time) }}</td>
            <td>{{ o.belong_date }}</td><td>{{ o.status }}</td><td>{{ expiryReason(o) }}</td>
            <td><button v-if="o.status==='待成交'" class="link" @click="cancel(o)">取消</button></td></tr>
            <tr v-if="!rows.length"><td colspan="9" class="muted">沒有符合的委託</td></tr>
          </tbody></table>
      </TableScroll>
    </div>`,
};

export const TradesPage = {
  components: { ErrorBox, HistoryDateFilter },
  setup() {
    const list = usePagedLoader((limit, offset, dates) => api.trades(limit, offset, dates));
    watch(() => market.tick, () => list.refresh());
    return { list, ...fmt };
  },
  template: `
    <div><h1>成交紀錄／資金明細</h1>
      <HistoryDateFilter date-label="成交日期" :loading="list.loading.value" @search="list.search" />
      <ErrorBox :error="list.error.value" />
      <TableScroll v-if="list.data.value" label="成交與資金明細表" :remote-page="list.data.value"
        :loading="list.loading.value" @change-page="list.goTo" v-slot="{ rows }">
        <table><thead><tr><th>成交時間</th><th>證券</th><th>買賣</th><th>價格</th><th>股數</th>
          <th>成交金額</th><th>手續費</th><th>交易稅</th><th>收付金額</th><th>已實現損益</th></tr></thead>
          <tbody><tr v-for="t in rows" :key="t.trade_uid">
            <td>{{ dt(t.trade_time) }}</td><td>{{ t.security_id }} {{ t.security_name }}</td><td>{{ t.side }}</td>
            <td>{{ price(t.price) }}</td><td>{{ money(t.quantity) }}</td><td>{{ money(t.amount, 2) }}</td>
            <td>{{ money(t.fee) }}</td><td>{{ money(t.tax) }}</td>
            <td :class="trendClass(t.net_amount)">{{ signed(t.net_amount) }}</td>
            <td :class="trendClass(t.realized_profit)">{{ signed(t.realized_profit) }}</td></tr>
            <tr v-if="!rows.length"><td colspan="10" class="muted">沒有符合的成交紀錄</td></tr>
          </tbody></table>
      </TableScroll>
    </div>`,
};

export const PortfolioPage = {
  components: { ErrorBox },
  setup() {
    const p = useLoader(() => api.portfolio());
    watch(() => market.tick, () => p.reload());
    return { p, securityHref, ...fmt };
  },
  template: `
    <div><h1>庫存與損益</h1>
      <ErrorBox :error="p.error.value" />
      <template v-if="p.data.value">
        <div class="kpis" aria-label="庫存與損益概況">
          <div class="kpi kpi-primary"><small>總資產</small><b>{{ money(p.data.value.total_assets) }}</b></div>
          <div class="kpi"><small>可用現金</small><b>{{ money(p.data.value.available_cash) }}</b></div>
          <div class="kpi"><small>凍結現金</small><b>{{ money(p.data.value.frozen_cash) }}</b></div>
          <div class="kpi"><small>持股市值</small><b>{{ money(p.data.value.holdings_value) }}</b></div>
        </div>
        <TableScroll label="持股與損益表" :rows="p.data.value.holdings" v-slot="{ rows }">
          <table><thead><tr><th>證券</th><th>股數</th><th>凍結</th><th>平均成本</th><th>現價</th><th>市值</th>
            <th>未實現損益</th><th>報酬率</th><th>今日損益</th></tr></thead>
            <tbody><tr v-for="h in rows" :key="h.security_id">
              <td><a :href="securityHref(h.security_id, h.security_name)">{{ h.security_id }} {{ h.security_name }}</a></td>
              <td>{{ money(h.quantity) }}</td><td>{{ money(h.frozen_quantity) }}</td><td>{{ money(h.average_cost, 4) }}</td>
              <td>{{ price(h.current_price) }}</td><td>{{ money(h.market_value) }}</td>
              <td :class="trendClass(h.unrealized_pnl)">{{ signed(h.unrealized_pnl, 0) }}</td>
              <td :class="trendClass(h.return_rate)">{{ pct(h.return_rate === null ? null : h.return_rate * 100) }}</td>
              <td :class="trendClass(h.today_pnl)">{{ signed(h.today_pnl, 0) }}</td></tr></tbody></table>
        </TableScroll>
      </template>
    </div>`,
};
