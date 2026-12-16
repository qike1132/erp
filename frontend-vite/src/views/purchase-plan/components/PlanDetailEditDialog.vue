<template>
  <UiDialog
    :open="open"
    max-width-class="max-w-[460px]"
    overlay-z-class="z-[var(--z-page-modal)]"
    content-z-class="z-[var(--z-page-modal)] sp-plan-edit-card"
    @update:open="onClose"
  >
    <template #title>
      <div class="sp-edit-title">编辑计划明细</div>
      <div class="sp-edit-sub">客户：{{ customer }} · 产品：{{ row?.product }}</div>
    </template>

    <div class="sp-edit-body">
      <!-- 后端业务失败 / 状态冲突：显示在此，弹窗不关、草稿保留 -->
      <div v-if="serverErr" class="sp-edit-err" data-test="err" role="alert">{{ serverErr }}</div>

      <div class="sp-edit-month">主单月份 <b>{{ planMonth }}</b>（日期只能选本月）</div>

      <label class="sp-edit-field">
        <span class="sp-edit-label">计划日期</span>
        <input
          v-model="date"
          type="date"
          data-test="date"
          :min="monthMin"
          :max="monthMax"
          :class="{ 'sp-edit-invalid': !!dateErr }"
        />
        <span class="sp-edit-hint">改期会重算该客户该产品的出货分配</span>
        <span v-if="dateErr" class="sp-edit-field-err" data-test="date-err">{{ dateErr }}</span>
      </label>

      <label class="sp-edit-field">
        <span class="sp-edit-label">计划数量</span>
        <input
          v-model.number="qty"
          type="number"
          data-test="qty"
          min="1"
          max="999999"
          step="1"
          :class="{ 'sp-edit-invalid': !!qtyErr }"
        />
        <span class="sp-edit-hint">
          已出货 <b>{{ shipped }}</b> 件
          <template v-if="shipped > 0">→ 数量不能低于 {{ shipped }}</template>
          ；增加数量需该客户该产品有订单余量
        </span>
        <span v-if="qtyErr" class="sp-edit-field-err" data-test="qty-err">{{ qtyErr }}</span>
      </label>

      <label class="sp-edit-field">
        <span class="sp-edit-label">备注</span>
        <textarea v-model="remark" rows="2" placeholder="选填" data-test="remark" />
      </label>
    </div>

    <template #footer>
      <button type="button" class="sp-edit-btn" data-test="cancel" :disabled="saving" @click="onClose(false)">取消</button>
      <button
        type="button"
        class="sp-edit-btn sp-edit-btn-primary"
        data-test="save"
        :disabled="saving"
        @click="save"
      >{{ saving ? '保存中…' : '保存' }}</button>
    </template>
  </UiDialog>
</template>

<script setup lang="ts">
// 明细行编辑弹窗（2026-12-07）。前端只做**预校验**（跨月、数量下限），
// 真正的守卫在后端 —— 前端校验只为即时反馈，不替代后端。
import { computed, ref, watch } from 'vue';
import { planApi } from '@/api';
import UiDialog from '@/components/ui/UiDialog.vue';
import type { PlanDayCustomerGroup } from './types';

type Row = PlanDayCustomerGroup['products'][number];

const props = defineProps<{
  open: boolean;
  row: Row | null;
  /** 主单月份 YYYY-MM：日期必须落在该月内（后端同样会校验跨月） */
  planMonth: string;
  customer: string;
}>();

const emit = defineEmits<{
  'update:open': [value: boolean];
  saved: [];
}>();

const date = ref('');
const qty = ref(1);
const remark = ref('');
const saving = ref(false);
const serverErr = ref('');

const shipped = computed(() => props.row?.shipped_qty ?? 0);

const monthMin = computed(() => `${props.planMonth}-01`);
const monthMax = computed(() => {
  const [y, m] = props.planMonth.split('-').map(Number);
  if (!y || !m) return '';
  const last = new Date(y, m, 0).getDate();
  return `${props.planMonth}-${String(last).padStart(2, '0')}`;
});

const dateErr = computed(() => {
  if (!date.value) return '请选择日期';
  if (!date.value.startsWith(props.planMonth)) return `日期必须落在主单月份 ${props.planMonth} 内`;
  return '';
});

const qtyErr = computed(() => {
  const n = Number(qty.value);
  if (!Number.isInteger(n) || n < 1) return '数量必须是大于 0 的整数';
  if (n > 999999) return '数量不能超过 999999';
  if (n < shipped.value) return `数量不能低于已出货的 ${shipped.value} 件`;
  return '';
});

// 每次打开重置为当前行数据；关闭时清掉上次的错误，避免下次开还挂着旧红字
// 2026-12-15 审计 H-01：备注必须预填原值——原实现恒置空并在保存时以空串覆写，
// 把 `来源订单:PO-xxx` 等溯源备注抹掉（删单/改量时按 remark 匹配的计划明细清理失配）。
watch(() => props.open, (v) => {
  if (v && props.row) {
    date.value = props.row.plan_date ?? `${props.planMonth}-01`;
    qty.value = props.row.qty;
    remark.value = props.row.remark ?? '';
    serverErr.value = '';
    saving.value = false;
  }
}, { immediate: true });

function onClose(v: boolean) {
  if (saving.value) return;
  emit('update:open', v);
}

async function save() {
  if (dateErr.value || qtyErr.value) return;
  if (!props.row?.detail_id) {
    serverErr.value = '该行缺少明细标识，无法编辑，请刷新后重试';
    return;
  }
  saving.value = true;
  serverErr.value = '';
  try {
    const payload: { plan_date: string; quantity: number; remark?: string } = {
      plan_date: date.value,
      quantity: Number(qty.value),
    };
    // 行数据带 remark（后端已下发）时原样回传预填值；行数据缺该字段且用户没改备注
    // 时不发 remark 键 —— 别用空串覆盖数据库里的既有备注（旧版响应 / 缓存兼容）。
    if (props.row.remark !== undefined || remark.value !== '') {
      payload.remark = remark.value;
    }
    await planApi.updateDetail(props.row.detail_id, payload);
    emit('saved');
    emit('update:open', false);
  } catch (e: unknown) {
    // 失败一律不关弹窗、草稿保留：用户可直接改后重试
    serverErr.value = extractMessage(e);
  } finally {
    saving.value = false;
  }
}

function extractMessage(e: unknown): string {
  const err = e as { response?: { data?: { detail?: string } }; message?: string };
  return err?.response?.data?.detail || err?.message || '保存失败，请重试';
}
</script>

<style scoped>
.sp-edit-title { font-size: var(--fs-body); font-weight: 700; color: var(--color-heading); }
.sp-edit-sub { font-size: var(--fs-caption); color: var(--color-text-muted); margin-top: 2px; }

.sp-edit-body { display: flex; flex-direction: column; gap: 14px; }

.sp-edit-err {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-danger-50, #fef2f2);
  color: var(--color-danger-700, #b91c1c);
  border: 1px solid #fecaca;
  font-size: var(--fs-caption);
  font-weight: 600;
}

.sp-edit-month {
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  background: var(--color-slate-100, #f1f5f9);
  border-radius: 8px;
  padding: 8px 11px;
}
.sp-edit-month b { color: var(--color-text-secondary); }

.sp-edit-field { display: flex; flex-direction: column; gap: 5px; }
.sp-edit-label { font-size: var(--fs-caption); font-weight: 700; color: var(--color-text-secondary); }

.sp-edit-field input,
.sp-edit-field textarea {
  width: 100%;
  padding: 8px 11px;
  border: 1px solid var(--color-border, #d0d5dd);
  border-radius: 8px;
  font-size: var(--fs-body-sm);
  font-family: inherit;
  color: var(--color-text);
}
.sp-edit-field input:focus,
.sp-edit-field textarea:focus {
  outline: 2px solid var(--color-primary-100);
  border-color: var(--color-primary-600);
}
.sp-edit-invalid { border-color: var(--color-danger-600, #dc2626) !important; }

.sp-edit-hint { font-size: 11px; color: var(--color-text-muted); }
.sp-edit-hint b { color: var(--color-text-secondary); }
.sp-edit-field-err { font-size: var(--fs-caption); color: var(--color-danger-600, #dc2626); font-weight: 600; }

.sp-edit-btn {
  padding: 8px 16px;
  border-radius: 8px;
  font-size: var(--fs-body-sm);
  font-weight: 700;
  cursor: pointer;
  font-family: inherit;
  border: 1px solid var(--color-border, #d0d5dd);
  background: #fff;
  color: var(--color-text);
}
.sp-edit-btn:hover:not([disabled]) { background: var(--color-slate-100, #f1f5f9); }
.sp-edit-btn-primary { background: var(--color-primary-600); border-color: var(--color-primary-600); color: #fff; }
.sp-edit-btn-primary:hover:not([disabled]) { background: var(--color-primary-700); }
.sp-edit-btn[disabled] { opacity: 0.5; cursor: not-allowed; }
</style>

<!-- 卡片由 UiDialog portal 到 body，scoped 够不到 -->
<style>
.sp-plan-edit-card {
  border-radius: var(--radius-modal, 28px) !important;
}
</style>
