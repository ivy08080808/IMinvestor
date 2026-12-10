// Shared UI components: status bar (market clock), error box, order panel.
import { ref, computed, watch, nextTick, onMounted, onUnmounted } from './vue.js';
import { api } from './api.js';
import { auth, market } from './store.js';
import { PAGE_SIZE, useLoader } from './useLoader.js';
import { POLL_MS } from './config.js';
import { PHASE_CLASS, SIDE } from './constants.js';
import { money, price, dt, shortOrderId } from './format.js';

export const ErrorBox = {
  props: { error: Object },
  template: `
    <div v-if="error" role="alert" :class="['error-box', error.notImplemented ? 'todo' : '']">
{{ error.message }}
      <small v-if="error.code && !error.notImplemented"> ({{ error.code }})</small>
    </div>`,
};

export const TableScroll = {
  props: {
    label: { type: String, required: true },
    rows: { type: Array, default: () => [] },
    remotePage: Object,
    loading: Boolean,
    resetKey: [String, Object],
  },
  emits: ['change-page'],
  setup(props, { emit }) {
    const localPage = ref(1);
    const pageCount = computed(() => Math.max(1, Math.ceil(props.rows.length / PAGE_SIZE)));
    const page = computed(() => props.remotePage?.page ?? localPage.value);
    const hasNext = computed(() => props.remotePage?.hasNext ?? (localPage.value < pageCount.value));
    const visibleRows = computed(() => {
      if (props.remotePage) return props.remotePage.rows;
      const offset = (localPage.value - 1) * PAGE_SIZE;
      return props.rows.slice(offset, offset + PAGE_SIZE);
    });

    watch(() => props.resetKey, () => { localPage.value = 1; });
    watch(pageCount, count => { localPage.value = Math.min(localPage.value, count); });

    function goTo(nextPage) {
      if (props.remotePage) emit('change-page', nextPage);
      else localPage.value = nextPage;
    }

    return { page, hasNext, visibleRows, goTo };
  },
  template: `
    <div class="table-scroll" role="region" :aria-label="label" :aria-busy="loading" tabindex="0">
      <slot :rows="visibleRows" />
    </div>
    <nav v-if="page > 1 || hasNext" class="table-pagination" :aria-label="label + '分頁'">
      <button type="button" class="button-quiet" :disabled="loading || page === 1" @click="goTo(page - 1)">上一頁</button>
      <span aria-live="polite">第 {{ page }} 頁</span>
      <button type="button" class="button-quiet" :disabled="loading || !hasNext" @click="goTo(page + 1)">下一頁</button>
    </nav>`,
};

export const OrderReference = {
  props: { value: { type: [String, Number], required: true } },
  setup(props) {
    const copied = ref(false);
    const showFull = ref(false);
    const fullField = ref(null);

    async function copy() {
      copied.value = false;
      try {
        await navigator.clipboard.writeText(String(props.value));
        showFull.value = false;
        copied.value = true;
      } catch {
        showFull.value = true;
        await nextTick();
        fullField.value?.focus();
        fullField.value?.select();
      }
    }

    return { shortOrderId, copied, showFull, fullField, copy };
  },
  template: `
    <span class="order-reference">
      <button type="button" class="order-reference-button" @click="copy"
        :title="'複製完整委託編號 ' + value">
        <code>{{ shortOrderId(value) }}</code>
        <span class="order-reference-action" aria-live="polite">{{ copied ? '已複製' : '複製' }}</span>
      </button>
      <input v-if="showFull" ref="fullField" class="order-reference-full" type="text" readonly
        :value="value" aria-label="完整委託編號">
    </span>`,
};

export const MarketSummary = {
  setup() {
    const portfolio = useLoader(() => api.portfolio());
    watch([
      () => market.status?.latest_price_date,
      () => market.account?.available_cash,
      () => market.account?.frozen_cash,
    ], () => {
      if (!portfolio.loading.value) portfolio.reload();
    });
    return { portfolio, market, money };
  },
  template: `
    <section class="kpis" aria-label="模擬帳戶概況">
      <div class="kpi kpi-primary">
        <small>總資產</small>
        <b><span class="unit">NT$</span>{{ money(portfolio.data.value?.total_assets) }}</b>
      </div>
      <div class="kpi">
        <small>可用現金</small>
        <b><span class="unit">NT$</span>{{ money(market.account?.available_cash ?? portfolio.data.value?.available_cash) }}</b>
      </div>
      <div class="kpi">
        <small>持股市值</small>
        <b><span class="unit">NT$</span>{{ money(portfolio.data.value?.holdings_value) }}</b>
      </div>
    </section>`,
};

// Top bar: Taipei time, market phase, belong date of a new order, cash summary.
// Polls every POLL_MS so two browser windows stay in sync.
export const StatusBar = {
  props: { showAccount: { type: Boolean, default: true } },
  setup() {
    const err = ref(null);
    let timer = null;
    async function poll() {
      try {
        market.status = await api.marketStatus();
        if (auth.isLoggedIn && !auth.isAdmin) {
          market.account = await api.account().catch(() => null);
        }
        market.tick += 1;
        err.value = null;
      } catch (e) {
        err.value = e;
      }
    }
    onMounted(() => { poll(); timer = setInterval(poll, POLL_MS); });
    onUnmounted(() => clearInterval(timer));
    const s = computed(() => market.status);
    const phaseClass = computed(() => s.value ? PHASE_CLASS[s.value.phase] : '');
    return { s, err, phaseClass, market, money, dt };
  },
  template: `
    <div class="status-bar">
      <template v-if="s">
        <span :class="['phase', phaseClass]">{{ s.phase_label }}</span>
        <span class="clock">台北 {{ dt(s.now) }}</span>
        <span v-if="s.can_place_order">新委託歸屬：<b>{{ s.order_belong_date }}</b></span>
        <span v-else class="warn">暫停下單</span>
        <span class="muted">最新行情：{{ s.latest_price_date || '尚無' }}</span>
        <span v-if="s.message" class="warn">{{ s.message }}</span>
      </template>
      <span v-else-if="err" class="warn">{{ err.message }}</span>
      <span v-else class="muted">載入市場狀態…</span>
      <span v-if="market.account && (showAccount || Number(market.account.frozen_cash) > 0)" class="account-status">
        <template v-if="showAccount">可用 {{ money(market.account.available_cash) }} ／ </template>
        凍結 {{ money(market.account.frozen_cash) }}
      </span>
      <span v-if="market.account?.status === '凍結'" class="warn">帳戶凍結</span>
    </div>`,
};

// Exact fee estimate with BigInt cents (mirrors backend app/fees.py).
function estimateBuyFreeze(priceInCents, quantity) {
  const cents = BigInt(priceInCents) * BigInt(quantity);
  let fee = (cents * 1425n) / 100000000n;
  if (fee < 1n) fee = 1n;
  return Number(cents) / 100 + Number(fee);
}

export const OrderPanel = {
  components: { ErrorBox, OrderReference },
  props: { securityId: String },
  emits: ['placed'],
  setup(props, { emit }) {
    const rule = ref(null);
    const ruleErr = ref(null);
    const side = ref(SIDE.BUY);
    const px = ref('');
    const qty = ref(1000);
    const submitErr = ref(null);
    const submittedOrder = ref(null);
    const busy = ref(false);

    async function loadRule() {
      try {
        rule.value = await api.orderRule(props.securityId);
        ruleErr.value = null;
        if (!px.value && rule.value.reference_price) px.value = rule.value.reference_price;
      } catch (e) { ruleErr.value = e; }
    }
    onMounted(loadRule);
    watch([
      () => market.status?.phase,
      () => market.status?.can_place_order,
      () => market.status?.order_belong_date,
    ], loadRule);

    const estimate = computed(() => {
      const quantity = Number(qty.value);
      const priceInCents = Math.round(Number(px.value) * 100);
      if (side.value !== SIDE.BUY || !Number.isSafeInteger(priceInCents) || priceInCents < 1
        || !Number.isSafeInteger(quantity) || quantity < 1) return null;
      return estimateBuyFreeze(priceInCents, quantity);
    });

    async function submit() {
      if (busy.value || !rule.value?.tradable) return;
      busy.value = true; submitErr.value = null; submittedOrder.value = null;
      try {
        const o = await api.placeOrder({
          security_id: props.securityId, side: side.value,
          price: String(px.value), quantity: Number(qty.value),
        });
        submittedOrder.value = o;
        emit('placed', o);
      } catch (e) { submitErr.value = e; }
      busy.value = false;
    }
    return { rule, ruleErr, side, px, qty, estimate, submit, submitErr, submittedOrder, busy, SIDE, price, money };
  },
  template: `
    <section class="card order-panel" aria-labelledby="place-order-title">
      <h2 id="place-order-title">限價下單</h2>
      <ErrorBox :error="ruleErr" />
      <form v-if="rule" @submit.prevent="submit">
        <p class="muted order-rule" v-if="rule.tradable">
          <span>歸屬交易日 {{ rule.order_belong_date }}</span>
          <span>參考價 {{ price(rule.reference_price) }}</span>
          <span>允許區間 {{ price(rule.limit_low) }} ～ {{ price(rule.limit_high) }}</span>
        </p>
        <p class="warn" v-else>{{ rule.reason }}</p>
        <fieldset class="order-side">
          <legend>買賣別</legend>
          <label><input type="radio" name="order-side" :value="SIDE.BUY" v-model="side"> 買進</label>
          <label><input type="radio" name="order-side" :value="SIDE.SELL" v-model="side"> 賣出</label>
        </fieldset>
        <div class="order-fields">
          <label>價格 <input type="number" step="0.01" min="0.01" v-model="px" required></label>
          <label>股數 <input type="number" step="1" min="1" v-model="qty" required></label>
        </div>
        <p class="order-estimate" v-if="estimate !== null">預估凍結金額（含手續費）：{{ money(estimate) }} 元</p>
        <button class="order-submit" type="submit" :disabled="busy || !rule.tradable">{{ busy ? '送出中…' : '送出委託' }}</button>
        <ErrorBox :error="submitErr" />
        <p class="success-box" v-if="submittedOrder" role="status">
          <span aria-hidden="true">✓</span> 已送出委託
          <OrderReference :value="submittedOrder.order_id" />
          ，歸屬 {{ submittedOrder.belong_date }}，將於該日 15:00 自動結算。
        </p>
      </form>
    </section>`,
};
