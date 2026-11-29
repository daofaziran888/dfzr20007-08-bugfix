<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in rows" :key="String(row.id)" :data-testid="`row-${row.id}`" :data-status="String(row.status)">
          <td v-for="column in meta.fields" :key="column">{{ display(row[column]) }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click="runAction(action, row)"
            >
              {{ action }}
            </button>
            <button
              v-if="detailEnabled"
              class="link"
              type="button"
              :data-testid="`detail-${row.id}`"
              @click="openDetail(row)"
            >
              详情
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <section v-if="detailVisible && detail" class="detail-panel" data-testid="detail-panel">
      <header class="page-head">
        <div>
          <h3>{{ meta.entity }}详情 · {{ detail.登记编号 || detail.id }}</h3>
          <p class="page-desc">来源关联、转办回执、受理更正与实际下达号</p>
        </div>
        <button class="btn" type="button" data-testid="close-detail" @click="detailVisible = false">关闭</button>
      </header>
      <dl class="detail-grid">
        <template v-if="meta.key === 'public_report'">
          <dt>受理状态</dt><dd>{{ display(detail.status) }}</dd>
          <dt>督办来源</dt><dd data-testid="detail-order">{{ detail.督办单 ? `${detail.督办单.登记编号}（${detail.督办单.status}）` : '尚未转办' }}</dd>
          <dt>转办回执</dt><dd data-testid="detail-receipt">{{ detail.转办回执 ? `${detail.转办回执.回执号} · ${detail.转办回执.回执状态}` : '尚未回执' }}</dd>
          <dt>实际下达号</dt><dd data-testid="detail-issued">{{ detail.实际下达号 || '尚未下达' }}</dd>
          <dt>负责补齐转办结果的人</dt><dd data-testid="detail-owner">{{ detail.负责补齐转办结果的人 || '—' }}</dd>
          <dt>补正是否已收到</dt><dd data-testid="detail-correction-received">{{ detail.补正已收到 ? '已收到' : '未收到' }}</dd>
        </template>
        <template v-else-if="meta.key === 'rectify_order'">
          <dt>举报来源</dt><dd data-testid="detail-report">{{ detail.source ? `${detail.source.report_no}（${detail.source.status}）` : '无举报来源' }}</dd>
          <dt>转办回执</dt><dd data-testid="detail-receipt">{{ detail.转办回执 ? detail.转办回执.回执号 : '未回执' }}</dd>
          <dt>负责补齐转办结果的人</dt><dd data-testid="detail-owner">{{ detail.负责补齐转办结果的人 || '—' }}</dd>
          <dt>补正是否已收到</dt><dd data-testid="detail-correction-received">{{ detail.补正已收到 ? '已收到' : '未收到' }}</dd>
          <dt>实际受理草稿</dt><dd data-testid="detail-acceptance">{{ detail.实际受理草稿 ? `${detail.实际受理草稿.受理号} · ${detail.实际受理草稿.受理状态}` : '—' }}</dd>
          <dt>旧草稿可继续至</dt><dd data-testid="detail-draft-until">{{ detail.旧草稿可继续至 || '已下达，不可继续' }}</dd>
          <dt>实际下达号</dt><dd data-testid="detail-issued">{{ detail.实际下达号 || '尚未下达' }}</dd>
        </template>
      </dl>

      <div v-if="detail.不可下达原因?.length" class="detail-warning" data-testid="detail-blockers">
        <strong>暂不能下达：</strong>
        <span>{{ detail.不可下达原因.join('；') }}</span>
      </div>

      <div class="detail-actions">
        <button
          v-if="meta.key === 'rectify_order' && detail.status !== '已确认'"
          class="btn primary"
          type="button"
          data-testid="detail-issue"
          :disabled="detail.可下达 === false || acting"
          @click="issueOrder"
        >
          核对来源并正式下达
        </button>
      </div>

      <form
        v-if="detail.source || meta.key === 'public_report'"
        class="detail-correction"
        @submit.prevent="submitCorrection"
      >
        <label class="create-field">
          <span>责任单位更正为</span>
          <input v-model="correctionUnit" data-testid="correction-unit" placeholder="例如：乙单位" required />
        </label>
        <button class="btn" type="submit" data-testid="submit-correction" :disabled="acting || !correctionUnit.trim()">
          追加受理更正
        </button>
      </form>

      <table v-if="detail.已经收到的改正?.length" class="data-table" data-testid="correction-list">
        <thead>
          <tr><th>更正号</th><th>更正前</th><th>更正后</th><th>提交人</th><th>提交时间</th><th>接收状态</th><th>改写范围</th></tr>
        </thead>
        <tbody>
          <tr v-for="item in detail.已经收到的改正" :key="item.id">
            <td>{{ item.更正号 }}</td>
            <td>{{ item.更正前责任单位 }}</td>
            <td>{{ item.更正后责任单位 }}</td>
            <td>{{ item.提交人 }}</td>
            <td>{{ item.提交时间 }}</td>
            <td>{{ item.接收状态 }}</td>
            <td>{{ item.改写范围 }}</td>
          </tr>
        </tbody>
      </table>
    </section>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" required />
        </label>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  loadEntry,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import type { EntryDetail, EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const detailEnabled = meta.key === 'public_report' || meta.key === 'rectify_order'
const detailVisible = ref(false)
const detail = ref<EntryDetail | null>(null)
const correctionUnit = ref('')
const acting = ref(false)
const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function display(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

async function openDetail(row: EntryRow) {
  errorMessage.value = ''
  correctionUnit.value = ''
  try {
    detail.value = await loadEntry(meta.key, Number(row.id))
    detailVisible.value = true
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '详情读取失败'
  }
}

async function refreshDetail() {
  if (!detail.value) return
  detail.value = await loadEntry(meta.key, Number(detail.value.id))
  await reload()
}

async function issueOrder() {
  if (!detail.value) return
  acting.value = true
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(detail.value.id), '下达督办', {
      operator: '督办专员',
    })
    if (!result.ok) throw new Error(result.message)
    await refreshDetail()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '下达失败'
  } finally {
    acting.value = false
  }
}

async function submitCorrection() {
  if (!detail.value) return
  acting.value = true
  errorMessage.value = ''
  try {
    const id = meta.key === 'public_report'
      ? Number(detail.value.id)
      : Number(detail.value.source?.report_id)
    const result = await applyAction('public_report', id, '更正责任单位', {
      operator: '接班人',
      values: { 责任单位: correctionUnit.value.trim() },
    })
    if (!result.ok) throw new Error(result.message)
    correctionUnit.value = ''
    await refreshDetail()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '受理更正失败'
  } finally {
    acting.value = false
  }
}

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  // 受理更正要求填写更正后的责任单位，统一走详情面板提交，避免空值。
  if (action === '更正责任单位') {
    await openDetail(row)
    return
  }
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    if (detailVisible.value && detail.value && Number(detail.value.id) === Number(row.id)) {
      await refreshDetail()
    } else {
      await reload()
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>
