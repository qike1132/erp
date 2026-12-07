<template>
  <UiDialog
    :open="open"
    max-width-class="max-w-[460px]"
    overlay-z-class="z-[var(--z-page-modal)]"
    content-z-class="z-[var(--z-page-modal)] sp-plan-del-card"
    @update:open="onClose"
  >
    <template #title>
      <div class="sp-del-title">删除这条计划明细？</div>
      <div class="sp-del-sub">此操作<b>不可撤销</b></div>
    </template>

    <div class="sp-del-body">
      <div v-if="serverErr" class="sp-del-err" data-test="err" role="alert">{{ serverErr }}</div>

      <div class="sp-del-summary">
        客户 <b>{{ customer }}</b> · 产品 <b>{{ row?.product }}</b><br />
        日期 <b>{{ row?.plan_date }}</b> · 数量 <b>{{ row?.qty }}</b> 件（已出货 {{ shipped }}）
      </div>
      <!-- 只有已出货的行才提改分配：未出货的行删了不影响任何分配，不必制造无谓警告 -->
      <div v-if="shipped > 0" class="sp-del-warn">
        删除后无法恢复。原本分配到本行的 <b>{{ shipped }}</b> 件出货会<b>自动改分配</b>到该客户该产品的其它计划行，
        其它行的「已出 / 待出」数字会变化。
      </div>
      <div v-else class="sp-del-warn">删除后无法恢复。本行未出货，删除不影响出货分配。</div>

      <label class="sp-del-field">
        <span class="sp-del-label">确认请输入 <code>删除</code></span>
        <input
          v-model="confirmText"
          type="text"
          data-test="input"
          placeholder="删除"
          autocomplete="off"
        />
        <span class="sp-del-hint">防误触：输入后「确认删除」才可点</span>
      </label>
    </div>

    <template #footer>
      <button type="button" class="sp-del-btn" data-test="cancel" :disabled="deleting" @click="onClose(false)">取消</button>
      <button
        type="button"
        class="sp-del-btn sp-del-btn-danger"
        data-test="confirm"
        :disabled="!canConfirm || deleting"
        @click="confirm"
      >{{ deleting ? '删除中…' : '确认删除' }}</button>
    </template>
  </UiDialog>
</template>

<script setup lang="ts">
// 明细行删除确认（2026-12-07）。硬删不可恢复，且会静默改变其它行的出货分配，
// 故要求手输「删除」才可点确认（不是普通「确定/取消」）。
import { computed, ref, watch } from 'vue';
import { planApi } from '@/api';
import UiDialog from '@/components/ui/UiDialog.vue';
import type { PlanDayCustomerGroup } from './types';

type Row = PlanDayCustomerGroup['products'][number];

const props = defineProps<{
  open: boolean;
  row: Row | null;
  customer: string;
}>();

const emit = defineEmits<{
  'update:open': [value: boolean];
  deleted: [];
}>();

const confirmText = ref('');
const deleting = ref(false);
const serverErr = ref('');

const shipped = computed(() => props.row?.shipped_qty ?? 0);
const canConfirm = computed(() => confirmText.value.trim() === '删除');

watch(() => props.open, (v) => {
  if (v) {
    confirmText.value = '';
    serverErr.value = '';
    deleting.value = false;
  }
}, { immediate: true });

function onClose(v: boolean) {
  if (deleting.value) return;
  emit('update:open', v);
}

async function confirm() {
  if (!canConfirm.value) return;
  if (!props.row?.detail_id) {
    serverErr.value = '该行缺少明细标识，无法删除，请刷新后重试';
    return;
  }
  deleting.value = true;
  serverErr.value = '';
  try {
    await planApi.deleteDetail(props.row.detail_id);
    emit('deleted');
    emit('update:open', false);
  } catch (e: unknown) {
    serverErr.value = extractMessage(e);
  } finally {
    deleting.value = false;
  }
}

function extractMessage(e: unknown): string {
  const err = e as { response?: { data?: { detail?: string } }; message?: string };
  return err?.response?.data?.detail || err?.message || '删除失败，请重试';
}
</script>

<style scoped>
.sp-del-title { font-size: var(--fs-body); font-weight: 700; color: var(--color-heading); }
.sp-del-sub { font-size: var(--fs-caption); color: var(--color-text-muted); margin-top: 2px; }
.sp-del-sub b { color: var(--color-danger-600, #dc2626); }

.sp-del-body { display: flex; flex-direction: column; gap: 12px; }

.sp-del-err {
  padding: 10px 12px;
  border-radius: 8px;
  background: var(--color-danger-50, #fef2f2);
  color: var(--color-danger-700, #b91c1c);
  border: 1px solid #fecaca;
  font-size: var(--fs-caption);
  font-weight: 600;
}

.sp-del-summary {
  font-size: var(--fs-caption);
  color: var(--color-text-muted);
  background: var(--color-slate-100, #f1f5f9);
  border-radius: 8px;
  padding: 10px 12px;
  line-height: 1.7;
}
.sp-del-summary b { color: var(--color-text-secondary); }

.sp-del-warn {
  background: var(--color-warning-50, #fffbeb);
  color: var(--color-warning-700, #b45309);
  border: 1px solid #fde68a;
  border-radius: 8px;
  padding: 10px 12px;
  font-size: var(--fs-caption);
  font-weight: 600;
  line-height: 1.6;
}

.sp-del-field { display: flex; flex-direction: column; gap: 5px; }
.sp-del-label { font-size: var(--fs-caption); font-weight: 700; color: var(--color-text-secondary); }
.sp-del-label code {
  background: var(--color-slate-100, #f1f5f9);
  padding: 1px 5px;
  border-radius: 4px;
  font-family: ui-monospace, Menlo, Consolas, monospace;
}
.sp-del-field input {
  width: 100%;
  padding: 8px 11px;
  border: 1px solid var(--color-border, #d0d5dd);
  border-radius: 8px;
  font-size: var(--fs-body-sm);
  font-family: inherit;
  color: var(--color-text);
}
.sp-del-field input:focus {
  outline: 2px solid var(--color-primary-100);
  border-color: var(--color-primary-600);
}
.sp-del-hint { font-size: 11px; color: var(--color-text-muted); }

.sp-del-btn {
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
.sp-del-btn:hover:not([disabled]) { background: var(--color-slate-100, #f1f5f9); }
.sp-del-btn-danger {
  background: var(--color-danger-600, #dc2626);
  border-color: var(--color-danger-600, #dc2626);
  color: #fff;
}
.sp-del-btn-danger:hover:not([disabled]) { background: var(--color-danger-700, #b91c1c); }
.sp-del-btn[disabled] { opacity: 0.5; cursor: not-allowed; }
</style>

<style>
.sp-plan-del-card {
  border-radius: var(--radius-modal, 28px) !important;
}
</style>
