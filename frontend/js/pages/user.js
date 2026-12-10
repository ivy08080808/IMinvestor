// User (一般使用者) pages. Owner: 模組 D (UI) — data comes from the API only.
import { ref, computed, watch } from '../vue.js';
import { api } from '../api.js';
import { auth, market } from '../store.js';
import { useLoader } from '../useLoader.js';
import { ErrorBox, OrderPanel, OrderReference } from '../components.js';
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
    <div class="card narrow">
      <div class="tabs">
        <button :class="{active: mode==='login'}" :disabled="submitting" @click="switchMode('login')">登入</button>
        <button :class="{active: mode==='register'}" :disabled="submitting" @click="switchMode('register')">註冊</button>
      </div>
      <form :key="mode" @submit.prevent="submit" class="stack">
        <label>使用者名稱 <input v-model="form.user_name" autocomplete="username" required maxlength="20"></label>
        <label v-if="mode==='register'">信箱 <input v-model="form.email" type="email" autocomplete="email" required maxlength="50"></label>
        <label>密碼 <input v-model="form.password" type="password" :autocomplete="mode==='login' ? 'current-password' : 'new-password'" required minlength="6"></label>
        <button type="submit" :disabled="submitting">{{ mode==='login' ? '登入' : '註冊並取得 1,000,000 元虛擬資金' }}</button>
      </form>
      <p v-if="message" class="ok" role="status">{{ message }}</p>
      <ErrorBox :error="error" />
    </div>`,
};

function securityHref(id, name) {
  const query = new URLSearchParams({ name });
  return '#/security/' + encodeURIComponent(id) + '?' + query;
}

const QuoteTable = {
  props: { rows: Array, removable: Boolean, emptyMessage: { type: String, default: '沒有資料' } },
  emits: ['remove'],
  setup() { return { securityHref, ...fmt }; },
  template: `
    <table>
      <thead><tr><th>代號</th><th>名稱</th><th>日期</th><th>昨收(參考價)</th><th>開盤</th><th>最高</th><th>最低</th>
        <th>收盤</th><th>漲跌</th><th>幅度</th><th>成交量</th><th v-if="removable"></th></tr></thead>
      <tbody>
        <tr v-for="r in rows" :key="r.security_id">
          <td><a :href="securityHref(r.security_id, r.security_name)">{{ r.security_id }}</a></td>
          <td>{{ r.security_name }}</td><td>{{ r.trade_date || '—' }}</td>
          <td>{{ price(r.prev_close) }}</td>
          <td>{{ price(r.open_price) }}</td><td>{{ price(r.high_price) }}</td><td>{{ price(r.low_price) }}</td>
          <td>{{ price(r.close_price) }}</td>
          <td :class="trendClass(r.change)">{{ signed(r.change) }}</td>
          <td :class="trendClass(r.change)">{{ pct(r.change_pct) }}</td>
          <td>{{ money(r.volume) }}</td>
          <td v-if="removable"><button class="link" @click="$emit('remove', r.security_id)">移除</button></td>
        </tr>
        <tr v-if="!rows || !rows.length"><td :colspan="removable ? 12 : 11" class="muted">{{ emptyMessage }}</td></tr>
      </tbody>
    </table>`,
};

export const MarketPage = {
  components: { ErrorBox, QuoteTable },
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
    return { q, result, error, loading, search };
  },
  template: `
    <div>
      <h2>行情查詢</h2>
      <form class="form-row" @submit.prevent="search">
        <input v-model="q" placeholder="輸入代號或名稱，例如 2330、台積、0050">
        <button type="submit" :disabled="loading">搜尋</button>
        <span class="muted" role="status">{{ loading ? '載入行情中…' : '' }}</span>
      </form>
      <h3>{{ result?.query ? '搜尋結果' : '成交量前 10 名' }}</h3>
      <ErrorBox :error="error" />
      <QuoteTable v-if="result" :rows="result.rows" :aria-busy="loading"
        :empty-message="result.query ? '找不到符合的證券' : '目前沒有可顯示的行情'" />
      <p class="muted">顯示最新一個交易日的行情（含當日開盤價）；漲跌以昨收（參考價）為基準。行情於每個交易日 15:00 自動更新。</p>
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
    const history = useLoader(() => api.history(props.id, from.value, to.value));
    const watchMsg = ref(''); const watchErr = ref(null);
    async function addWatch() {
      watchErr.value = null;
      try { await api.addWatch(props.id); watchMsg.value = '已加入自選股'; } catch (e) { watchErr.value = e; }
    }
    return { quote, securityName, history, from, to, addWatch, watchMsg, watchErr, isUser: computed(() => !auth.isAdmin), ...fmt };
  },
  template: `
    <div>
      <h2>{{ id }} <span v-if="securityName">{{ securityName }}</span>
        <button v-if="isUser" class="small" @click="addWatch">＋自選股</button>
        <span class="ok small-text">{{ watchMsg }}</span></h2>
      <ErrorBox :error="quote.error.value" /><ErrorBox :error="watchErr" />
      <div class="card" v-if="quote.data.value">
        <span>收盤 <b :class="trendClass(quote.data.value.change)">{{ price(quote.data.value.close_price) }}</b></span>
        <span :class="trendClass(quote.data.value.change)"> {{ signed(quote.data.value.change) }} ({{ pct(quote.data.value.change_pct) }})</span>
        <span class="muted">｜昨收 {{ price(quote.data.value.prev_close) }}｜開 {{ price(quote.data.value.open_price) }}｜高 {{ price(quote.data.value.high_price) }}｜低 {{ price(quote.data.value.low_price) }}｜{{ quote.data.value.trade_date }}</span>
      </div>
      <OrderPanel v-if="isUser" :security-id="id" />
      <div class="card">
        <h3>歷史行情</h3>
        <form class="form-row" @submit.prevent="history.reload()">
          <label>從 <input type="date" v-model="from"></label><label>到 <input type="date" v-model="to"></label>
          <button type="submit">查詢</button>
        </form>
        <ErrorBox :error="history.error.value" />
        <table v-if="history.data.value">
          <thead><tr><th>日期</th><th>昨收(參考價)</th><th>開盤</th><th>最高</th><th>最低</th><th>收盤</th><th>漲跌</th><th>幅度</th><th>成交量</th></tr></thead>
          <tbody><tr v-for="b in history.data.value" :key="b.trade_date">
            <td>{{ b.trade_date }}</td><td>{{ price(b.prev_close) }}</td><td>{{ price(b.open_price) }}</td><td>{{ price(b.high_price) }}</td>
            <td>{{ price(b.low_price) }}</td><td>{{ price(b.close_price) }}</td>
            <td :class="trendClass(b.change)">{{ signed(b.change) }}</td><td :class="trendClass(b.change)">{{ pct(b.change_pct) }}</td>
            <td>{{ money(b.volume) }}</td></tr></tbody>
        </table>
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
    <div><h2>自選股</h2>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <QuoteTable :rows="list.data.value || []" removable @remove="remove" />
    </div>`,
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
  components: { ErrorBox, OrderReference },
  setup() {
    const status = ref('');
    const list = useLoader(() => api.orders(status.value || undefined));
    const error = ref(null);
    async function cancel(o) {
      error.value = null;
      try {
        await api.cancelOrder(o.order_id);
        market.refreshRequest += 1;
      } catch (e) {
        error.value = e;
      }
      list.reload();
    }
    watch(status, () => list.reload());
    watch(() => market.tick, () => list.reload());   // see settlement results / other window
    return { status, list, cancel, error, ORDER_STATUS, expiryReason, ...fmt };
  },
  template: `
    <div><h2>委託紀錄</h2>
      <div class="form-row"><select v-model="status"><option value="">全部狀態</option>
        <option v-for="s in ORDER_STATUS" :key="s" :value="s">{{ s }}</option></select></div>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <table v-if="list.data.value"><thead><tr><th>委託編號</th><th>證券</th><th>買賣</th><th>價格</th><th>股數</th>
        <th>送出時間</th><th>歸屬日</th><th>狀態</th><th>失效原因</th><th></th></tr></thead>
        <tbody><tr v-for="o in list.data.value" :key="o.order_id">
          <td><OrderReference :value="o.order_id" /></td><td>{{ o.security_id }} {{ o.security_name }}</td><td>{{ o.side }}</td>
          <td>{{ price(o.price) }}</td><td>{{ money(o.quantity) }}</td><td>{{ dt(o.submit_time) }}</td>
          <td>{{ o.belong_date }}</td><td>{{ o.status }}</td><td>{{ expiryReason(o) }}</td>
          <td><button v-if="o.status==='待成交'" class="link" @click="cancel(o)">取消</button></td></tr></tbody></table>
    </div>`,
};

export const TradesPage = {
  components: { ErrorBox },
  setup() {
    const list = useLoader(() => api.trades());
    watch(() => market.tick, () => list.reload());
    return { list, ...fmt };
  },
  template: `
    <div><h2>成交紀錄／資金明細</h2>
      <ErrorBox :error="list.error.value" />
      <table v-if="list.data.value"><thead><tr><th>成交時間</th><th>證券</th><th>買賣</th><th>價格</th><th>股數</th>
        <th>成交金額</th><th>手續費</th><th>交易稅</th><th>收付金額</th><th>已實現損益</th></tr></thead>
        <tbody><tr v-for="t in list.data.value" :key="t.trade_id">
          <td>{{ dt(t.trade_time) }}</td><td>{{ t.security_id }} {{ t.security_name }}</td><td>{{ t.side }}</td>
          <td>{{ price(t.price) }}</td><td>{{ money(t.quantity) }}</td><td>{{ money(t.amount, 2) }}</td>
          <td>{{ money(t.fee) }}</td><td>{{ money(t.tax) }}</td>
          <td :class="trendClass(t.net_amount)">{{ signed(t.net_amount) }}</td>
          <td :class="trendClass(t.realized_profit)">{{ signed(t.realized_profit) }}</td></tr></tbody></table>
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
    <div><h2>庫存與損益</h2>
      <ErrorBox :error="p.error.value" />
      <template v-if="p.data.value">
        <div class="card kpis">
          <div><small>總資產</small><b>{{ money(p.data.value.total_assets) }}</b></div>
          <div><small>可用現金</small><b>{{ money(p.data.value.available_cash) }}</b></div>
          <div><small>凍結現金</small><b>{{ money(p.data.value.frozen_cash) }}</b></div>
          <div><small>持股市值</small><b>{{ money(p.data.value.holdings_value) }}</b></div>
        </div>
        <table><thead><tr><th>證券</th><th>股數</th><th>凍結</th><th>平均成本</th><th>現價</th><th>市值</th>
          <th>未實現損益</th><th>報酬率</th><th>今日損益</th></tr></thead>
          <tbody><tr v-for="h in p.data.value.holdings" :key="h.security_id">
            <td><a :href="securityHref(h.security_id, h.security_name)">{{ h.security_id }} {{ h.security_name }}</a></td>
            <td>{{ money(h.quantity) }}</td><td>{{ money(h.frozen_quantity) }}</td><td>{{ money(h.average_cost, 4) }}</td>
            <td>{{ price(h.current_price) }}</td><td>{{ money(h.market_value) }}</td>
            <td :class="trendClass(h.unrealized_pnl)">{{ signed(h.unrealized_pnl, 0) }}</td>
            <td :class="trendClass(h.return_rate)">{{ pct(h.return_rate === null ? null : h.return_rate * 100) }}</td>
            <td :class="trendClass(h.today_pnl)">{{ signed(h.today_pnl, 0) }}</td></tr></tbody></table>
      </template>
    </div>`,
};
