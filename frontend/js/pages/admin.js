// Admin (業務經營者) pages. Owner: 模組 D (UI) — data comes from the API only.
import { nextTick, ref, watch } from '../vue.js';
import { api } from '../api.js';
import { market } from '../store.js';
import { useLoader, usePagedLoader } from '../useLoader.js';
import { ErrorBox } from '../components.js';
import { CATEGORIES, SECURITY_STATUS, ACCOUNT_STATUS } from '../constants.js';
import { money, price, dt, pct, isoDate } from '../format.js';

export const AdminSecuritiesPage = {
  components: { ErrorBox },
  setup() {
    const q = ref('');
    const list = usePagedLoader((limit, offset, query) => api.admin.securities(query, limit, offset), '');
    const form = ref({ security_id: '', security_name: '', category_id: 1, status: SECURITY_STATUS.ACTIVE });
    const error = ref(null);
    async function create() {
      error.value = null;
      try { await api.admin.createSecurity(form.value); list.refresh(); } catch (e) { error.value = e; }
    }
    async function toggle(s) {
      error.value = null;
      const status = s.status === SECURITY_STATUS.ACTIVE ? SECURITY_STATUS.DISABLED : SECURITY_STATUS.ACTIVE;
      try { await api.admin.updateSecurity(s.security_id, { status }); list.refresh(); } catch (e) { error.value = e; }
    }
    async function setCategory(s, category_id) {
      error.value = null;
      try { await api.admin.updateSecurity(s.security_id, { category_id: Number(category_id) }); list.refresh(); }
      catch (e) { error.value = e; }
    }
    return { q, list, form, create, toggle, setCategory, error, CATEGORIES };
  },
  template: `
    <div><h1>證券管理</h1>
      <form class="form-row" @submit.prevent="list.search(q.trim())"><input v-model="q" aria-label="證券代號或名稱" placeholder="代號或名稱"><button :disabled="list.loading.value">查詢</button></form>
      <div class="card"><h3>新增證券</h3>
        <form class="form-row" @submit.prevent="create">
          <input v-model="form.security_id" aria-label="新增證券代號" placeholder="代號" required maxlength="10">
          <input v-model="form.security_name" aria-label="新增證券名稱" placeholder="名稱" required maxlength="50">
          <select v-model.number="form.category_id" aria-label="新增證券類別"><option v-for="c in CATEGORIES" :key="c.id" :value="c.id">{{ c.name }}</option></select>
          <button>新增</button></form></div>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <TableScroll v-if="list.data.value" label="證券管理表" :remote-page="list.data.value"
        :loading="list.loading.value" @change-page="list.goTo" v-slot="{ rows }">
        <table><thead><tr><th>代號</th><th>名稱</th><th>類別</th><th>狀態</th><th></th></tr></thead>
          <tbody><tr v-for="s in rows" :key="s.security_id">
            <td>{{ s.security_id }}</td><td>{{ s.security_name }}</td>
            <td><select :aria-label="s.security_id + ' 類別'" :value="s.category_id" @change="setCategory(s, $event.target.value)">
              <option v-for="c in CATEGORIES" :key="c.id" :value="c.id">{{ c.name }}</option></select></td>
            <td>{{ s.status }}</td>
            <td><button class="link" @click="toggle(s)">{{ s.status === '啟用' ? '停用' : '啟用' }}</button></td></tr>
            <tr v-if="!rows.length"><td colspan="5" class="muted">沒有符合的證券</td></tr>
          </tbody></table>
      </TableScroll>
    </div>`,
};

const taipeiCalendarDate = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Taipei' });
const calendarWeekday = new Intl.DateTimeFormat('zh-TW', { timeZone: 'UTC', weekday: 'long' });

export const AdminCalendarPage = {
  components: { ErrorBox },
  setup() {
    const now = Date.now();
    const from = ref(taipeiCalendarDate.format(now));
    const to = ref(taipeiCalendarDate.format(now + 6 * 864e5));
    const list = useLoader(async (start = from.value, end = to.value) => {
      const rows = await api.admin.calendar(start, end);
      return { start, end, rows: [...rows].reverse() };
    });
    const error = ref(null);
    const confirmation = ref(null);
    const pendingChange = ref(null);
    const saving = ref(false);
    function askToChange(day) {
      pendingChange.value = { calendar_date: day.calendar_date, is_trading_day: !day.is_trading_day };
      confirmation.value.showModal();
    }
    async function confirmChange() {
      if (saving.value || !confirmation.value.open || !pendingChange.value) return;
      const change = pendingChange.value;
      const { start, end } = list.data.value;
      saving.value = true;
      confirmation.value.close();
      error.value = null;
      try {
        await api.admin.setCalendarDay(change);
        await list.reload(start, end);
      } catch (e) { error.value = e; }
      finally { saving.value = false; }
    }
    const weekday = date => calendarWeekday.format(new Date(date));
    const isWeekend = date => [0, 6].includes(new Date(date).getUTCDay());
    return { from, to, list, confirmation, pendingChange, saving, askToChange, confirmChange, error, weekday, isWeekend };
  },
  template: `
    <div><h1>交易日曆</h1>
      <p class="muted">設為休市時，待成交委託會順延。恢復交易時，系統會依原送出時間調回符合條件的待成交委託。</p>
      <form class="form-row" @submit.prevent="list.reload()">
        <label>從 <input type="date" v-model="from"></label><label>到 <input type="date" v-model="to"></label><button>查詢</button></form>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <dialog ref="confirmation" class="calendar-confirmation" aria-labelledby="calendar-confirmation-title"
        aria-describedby="calendar-confirmation-detail" @close="pendingChange = null">
        <h2 id="calendar-confirmation-title">確認變更交易日曆狀態？</h2>
        <p id="calendar-confirmation-detail" v-if="pendingChange">
          {{ pendingChange.calendar_date }} 將設為{{ pendingChange.is_trading_day ? '交易日' : '休市' }}。
        </p>
        <form method="dialog" class="calendar-confirmation-actions">
          <button class="link" autofocus>取消</button>
          <button type="button" @click="confirmChange">確認</button>
        </form>
      </dialog>
      <TableScroll v-if="list.data.value" label="交易日曆表" :rows="list.data.value.rows"
        :reset-key="list.data.value.start + '/' + list.data.value.end" v-slot="{ rows }">
        <table><thead><tr><th>日期</th><th>交易日</th><th></th></tr></thead>
          <tbody><tr v-for="d in rows" :key="d.calendar_date">
            <td>{{ d.calendar_date }}（{{ weekday(d.calendar_date) }}）</td><td>{{ d.is_trading_day ? '是' : '休市' }}</td>
            <td><span v-if="isWeekend(d.calendar_date)" class="muted">固定休市</span>
              <button v-else class="link" :disabled="saving || list.loading.value" @click="askToChange(d)">{{ d.is_trading_day ? '設為休市' : '設為交易日' }}</button></td></tr></tbody></table>
      </TableScroll>
    </div>`,
};

export const AdminUsersPage = {
  components: { ErrorBox },
  setup() {
    const q = ref('');
    const list = usePagedLoader((limit, offset, query) => api.admin.users(query, limit, offset), '');
    const selected = ref(null);
    const detail = ref(null);
    const error = ref(null);
    async function toggle(u) {
      error.value = null;
      const status = u.account_status === ACCOUNT_STATUS.ACTIVE ? ACCOUNT_STATUS.FROZEN : ACCOUNT_STATUS.ACTIVE;
      try { await api.admin.setAccountStatus(u.user_id, status); list.refresh(); } catch (e) { error.value = e; }
    }
    async function open(u) {
      selected.value = u; detail.value = null; error.value = null;
      try {
        const [portfolio, orders, trades] = await Promise.all([
          api.admin.userPortfolio(u.user_id), api.admin.userOrders(u.user_id), api.admin.userTrades(u.user_id)]);
        detail.value = { portfolio, orders, trades };
      } catch (e) { error.value = e; }
    }
    return { q, list, toggle, open, selected, detail, error, money, dt };
  },
  template: `
    <div><h1>使用者管理</h1>
      <p class="muted">系統不提供刪除使用者；停用帳戶請使用「凍結」，交易紀錄完整保留。</p>
      <form class="form-row" @submit.prevent="list.search(q.trim())"><input v-model="q" aria-label="使用者名稱或信箱" placeholder="名稱或信箱"><button :disabled="list.loading.value">查詢</button></form>
      <ErrorBox :error="list.error.value" /><ErrorBox :error="error" />
      <TableScroll v-if="list.data.value" label="使用者管理表" :remote-page="list.data.value"
        :loading="list.loading.value" @change-page="list.goTo" v-slot="{ rows }">
        <table><thead><tr><th>ID</th><th>名稱</th><th>信箱</th><th>角色</th><th>帳戶</th><th>可用</th><th>凍結</th><th></th></tr></thead>
          <tbody><tr v-for="u in rows" :key="u.user_id">
            <td>{{ u.user_id }}</td><td><a href="" @click.prevent="open(u)">{{ u.user_name }}</a></td><td>{{ u.email }}</td><td>{{ u.role }}</td>
            <td>{{ u.account_status || '—' }}</td><td>{{ money(u.available_cash) }}</td><td>{{ money(u.frozen_cash) }}</td>
            <td><button v-if="u.account_status" class="link" @click="toggle(u)">{{ u.account_status === '啟用' ? '凍結' : '解凍' }}</button></td></tr>
            <tr v-if="!rows.length"><td colspan="8" class="muted">沒有符合的使用者</td></tr>
          </tbody></table>
      </TableScroll>
      <div class="card" v-if="selected && detail">
        <h3>{{ selected.user_name }}：總資產 {{ money(detail.portfolio.total_assets) }}</h3>
        <p>持股 {{ detail.portfolio.holdings.length }} 檔｜委託 {{ detail.orders.length }} 筆｜成交 {{ detail.trades.length }} 筆</p>
      </div>
    </div>`,
};

export const AdminStatsPage = {
  components: { ErrorBox },
  setup() {
    const from = ref(isoDate(new Date(Date.now() - 30 * 864e5)));
    const to = ref(isoDate(new Date()));
    const list = useLoader(() => api.admin.securityStats(from.value, to.value));
    return { from, to, list, money, pct };
  },
  template: `
    <div><h1>全站交易統計</h1>
      <form class="form-row" @submit.prevent="list.reload()">
        <label>從 <input type="date" v-model="from"></label><label>到 <input type="date" v-model="to"></label><button>查詢</button></form>
      <ErrorBox :error="list.error.value" />
      <TableScroll v-if="list.data.value" label="全站交易統計表" :rows="list.data.value"
        :reset-key="list.data.value" v-slot="{ rows }">
        <table><thead><tr><th>證券</th><th>委託數</th><th>成交數</th><th>委託成交率</th><th>成交股數</th></tr></thead>
          <tbody><tr v-for="s in rows" :key="s.security_id">
            <td>{{ s.security_id }} {{ s.security_name }}</td><td>{{ money(s.order_count) }}</td><td>{{ money(s.filled_count) }}</td>
            <td>{{ pct(s.fill_rate === null ? null : s.fill_rate * 100) }}</td><td>{{ money(s.filled_shares) }}</td></tr></tbody></table>
      </TableScroll>
    </div>`,
};

export const AdminOverdueOrdersPage = {
  components: { ErrorBox },
  setup() {
    const selected = ref(null);
    const detailTitle = ref(null);
    const days = usePagedLoader((limit, offset) => api.admin.overdueOrderDays(limit, offset));
    const orders = usePagedLoader((limit, offset, date) => date ? api.admin.overdueOrders(date, limit, offset) : []);
    async function open(date) {
      selected.value = selected.value === date ? null : date;
      if (!selected.value) return;
      orders.search(selected.value);
      await nextTick();
      detailTitle.value?.focus();
    }
    watch(() => market.tick, () => {
      days.refresh();
      if (!selected.value || orders.loading.value) return;
      if (orders.data.value?.filter === selected.value) orders.refresh();
      else orders.search(selected.value);
    });
    return { selected, detailTitle, days, orders, open, dt, money, price };
  },
  template: `
    <div><h1>逾時未結算委託</h1>
      <p class="muted">歸屬日台北時間 17:00 起，仍待成交的委託會列在此處。點選日期查看明細。</p>
      <ErrorBox :error="days.error.value" />
      <TableScroll v-if="days.data.value" label="逾時委託歸屬日" :remote-page="days.data.value"
        :loading="days.loading.value" @change-page="days.goTo" v-slot="{ rows }">
        <table><thead><tr><th>歸屬日</th><th>逾時未結算筆數</th></tr></thead>
          <tbody><tr v-for="day in rows" :key="day.belong_date">
            <td><button class="link" :aria-expanded="selected === day.belong_date" @click="open(day.belong_date)">
              {{ day.belong_date }}</button></td><td>{{ money(day.pending_count) }}</td></tr>
            <tr v-if="!rows.length"><td colspan="2" class="muted">目前沒有逾時未結算的委託</td></tr></tbody></table>
      </TableScroll>
      <section v-if="selected" class="card" aria-labelledby="overdue-order-title">
        <h2 id="overdue-order-title" ref="detailTitle" tabindex="-1">{{ selected }} 逾時委託明細</h2>
        <ErrorBox :error="orders.error.value" />
        <TableScroll v-if="orders.data.value?.filter === selected" label="逾時委託明細表" :remote-page="orders.data.value"
          :loading="orders.loading.value" @change-page="orders.goTo" v-slot="{ rows }">
          <table><thead><tr><th>使用者</th><th>證券</th><th>買賣</th><th>價格</th><th>股數</th><th>送出時間</th></tr></thead>
            <tbody><tr v-for="o in rows" :key="o.order_uid">
              <td>{{ o.user_name }}</td><td>{{ o.security_id }} {{ o.security_name }}</td><td>{{ o.side }}</td>
              <td>{{ price(o.price) }}</td><td>{{ money(o.quantity) }}</td><td>{{ dt(o.submit_time) }}</td></tr>
              <tr v-if="!rows.length"><td colspan="6" class="muted">這一天已無逾時委託</td></tr></tbody></table>
        </TableScroll>
        <p v-else-if="orders.loading.value" role="status" class="muted">載入明細中…</p>
      </section>
    </div>`,
};
