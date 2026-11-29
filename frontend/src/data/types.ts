/** 纯前端数据层的公共类型：与全栈版后端返回的结构保持一致，换回后端时页面不用改。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: unknown
}

export type TransferReceipt = {
  id: number
  回执号: string
  举报登记编号: string
  督办登记编号: string
  督办单id: number
  提交人: string
  提交人列表?: string[]
  提交次数: number
  回执状态: string
  补齐转办结果负责人: string
  补正已收到?: boolean
  [field: string]: unknown
}

export type Acceptance = {
  id: number
  受理号: string
  举报登记编号: string
  督办登记编号: string
  督办单id: number
  受理状态: string
  [field: string]: unknown
}

export type Correction = {
  id: number
  更正号: string
  更正前责任单位: string
  更正后责任单位: string
  提交人: string
  提交时间: string
  接收状态: string
  改写范围: string
  [field: string]: unknown
}

export type EntryDetail = EntryRow & {
  转办回执?: TransferReceipt | null
  实际受理草稿?: Acceptance | null
  督办单?: EntryRow | null
  已经收到的改正?: Correction[]
  负责补齐转办结果的人?: string
  实际下达号?: string | null
  旧草稿可继续至?: string | null
  可下达?: boolean
  不可下达原因?: string[]
  公众举报?: EntryRow | null
  source?: { report_id: number | null; report_no: string; status: string | null } | null
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
