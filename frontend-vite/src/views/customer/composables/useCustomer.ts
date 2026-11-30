/**
 * useCustomer — 客户管理页面业务逻辑
 *
 * 封装客户列表查询（服务端分页+搜索+状态筛选）、
 * 新增/编辑表单状态、增删改 mutations、启用/停用与删除确认。
 */
import { ref, reactive, computed } from 'vue'
import { useQuery, keepPreviousData } from '@tanstack/vue-query'
import { showToast } from '@/composables/useToast'
import { customerApi } from '@/api'
import { useApiMutation } from '@/composables/useApiMutation'
import { useDebouncedSearch } from '@/composables/useDebouncedSearch'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { invalidateCustomerRenameQueries } from '@/utils/queryKeys'
import type { Customer } from '@/types'
import { PHONE_RE, PHONE_INVALID_MSG } from '@/utils/validators' // L-16（2026-11-21 审计）：手机号正则提为共享常量，删除与 useSupplier 的重复

/** 客户表单数据 */
export interface CustomerFormData {
  id: number
  name: string
  contact: string
  phone: string
  address: string
  note: string
}

export function useCustomer() {
  const searchTerm = ref('')
  const currentPage = ref(1)
  const perPage = 15

  const { debounceSearch } = useDebouncedSearch()
  const debouncedSearch = ref('')

  function onSearchInput() {
    debounceSearch(() => {
      debouncedSearch.value = searchTerm.value
      currentPage.value = 1
    })
  }

  // L-14 / N-35（2026-11-21 审计）：删除死状态 statusFilter——
  // 页面无任何状态筛选 UI（CustomerView 未解构），恒为 'all' 的 ref 只会在
  // queryKey 里制造假依赖、白白干扰缓存命中。
  const { data: result, isLoading, isFetching } = useQuery({
    queryKey: ['customers-list', () => debouncedSearch.value, () => currentPage.value],
    queryFn: () =>
      customerApi.list({
        per_page: perPage,
        page: currentPage.value,
        search: debouncedSearch.value || undefined,
      }),
    staleTime: 30_000,
    gcTime: 60_000,
    placeholderData: keepPreviousData,
  })

  const customers = computed<Customer[]>(() => {
    const raw = result.value?.customers ?? []
    return raw.map((c: Customer) => ({ ...c, status: c.status === true || String(c.status) === 'active' }))
  })

  const totalItems = computed(() => result.value?.total ?? customers.value.length)
  const totalPages = computed(() => Math.ceil(totalItems.value / perPage) || 1)

  const formVisible = ref(false)
  const formMode = ref<'add' | 'edit'>('add')
  const submitting = ref(false)
  const form = reactive<CustomerFormData>({ id: 0, name: '', contact: '', phone: '', address: '', note: '' })

  function resetForm() {
    Object.assign(form, { id: 0, name: '', contact: '', phone: '', address: '', note: '' })
  }

  function openForm(mode: 'add' | 'edit', row?: Customer) {
    formMode.value = mode
    if (mode === 'edit' && row) {
      Object.assign(form, {
        id: row.id,
        name: row.name,
        contact: row.contact || '',
        phone: row.phone || '',
        address: row.address || '',
        note: row.note || '',
      })
    } else {
      resetForm()
    }
    formVisible.value = true
  }

  // 增删改/启停都会改变「启用客户名称」下拉的成员（staleTime 5 分钟），必须一并失效，
  // 否则用户会选到已改名/已删除的旧名并写回冗余客户名列。
  const CUSTOMER_WRITE_KEYS = ['customers-list', 'customer-active-names']

  const addMutation = useApiMutation((data: CustomerFormData) => customerApi.create(data), {
    invalidateKeys: [...CUSTOMER_WRITE_KEYS],
    successMsg: '客户创建成功',
  })

  const editMutation = useApiMutation((data: CustomerFormData) => customerApi.update(data.id, data), {
    invalidateKeys: [...CUSTOMER_WRITE_KEYS],
    // 客户改名会改变 /stock 客户列、报表、订单/采购/贝莱/外包列表里的展示名（后端
    // 已级联改写冗余列）；这些 query 被 sessionStorage 持久化，不失效就会直接命中
    // 旧快照、连请求都不发（2026-11-30 报障：改名后 /stock 仍显示旧客户名）。
    invalidate: invalidateCustomerRenameQueries,
    successMsg: '修改已保存',
  })

  const toggleMutation = useApiMutation((id: number) => customerApi.toggleStatus(id), {
    invalidateKeys: [...CUSTOMER_WRITE_KEYS],
  })

  const deleteMutation = useApiMutation((id: number) => customerApi.delete(id), {
    invalidateKeys: [...CUSTOMER_WRITE_KEYS],
    successMsg: '客户已删除',
  })

  const confirmDialog = useConfirmDialog()

  async function handleSubmit() {
    if (!form.name?.trim()) {
      showToast('客户名称不能为空', 'warning')
      return
    }
    if (form.phone && !PHONE_RE.test(form.phone)) {
      showToast(PHONE_INVALID_MSG, 'warning')
      return
    }
    submitting.value = true
    try {
      if (formMode.value === 'add') await addMutation.mutate(form)
      else await editMutation.mutate(form)
      formVisible.value = false
    } catch {
      /* useApiMutation already shows error */
    } finally {
      submitting.value = false
    }
  }

  const actionId = ref<number | null>(null)

  async function handleToggle(row: Customer) {
    const action = row.status ? '禁用' : '启用'
    if (!(await confirmDialog.confirm(`确定要${action}客户「${row.name}」吗？`))) return
    actionId.value = row.id
    try {
      await toggleMutation.mutate(row.id)
    } finally {
      actionId.value = null
    }
  }

  async function handleDelete(row: Customer) {
    if (!(await confirmDialog.confirm(`删除客户「${row.name}」后不可恢复，确认继续？`))) return
    actionId.value = row.id
    try {
      await deleteMutation.mutate(row.id)
    } finally {
      actionId.value = null
    }
  }

  return {
    searchTerm,
    currentPage,
    perPage,
    onSearchInput,
    isLoading,
    isFetching,
    customers,
    totalItems,
    totalPages,
    formVisible,
    formMode,
    submitting,
    form,
    openForm,
    handleSubmit,
    actionId,
    handleToggle,
    handleDelete,
    confirmDialog,
  }
}