/** 交班分段领取接口封装：所有路径走 vite 代理 /api -> FastAPI。 */
import { request } from './client'

export const HANDOVER_SHIFT = 'JB-20261208'
export const DEVICE_RETENTION_CAP = 200

/** 演练开关：打开后所有 handover 请求在浏览器侧直接失败，用于演示断网办理。 */
let drillOffline = false
export function setDrillOffline(value: boolean) {
  drillOffline = value
}
export function isDrillOffline() {
  return drillOffline
}

export type HoState = 'center' | 'delivered' | 'field_registered' | 'archived' | 'conflict'

export interface HoItem {
  orig_no: string
  seq: number
  source_id: number
  window_id: string
  window_name: string
  urgent: boolean
  urgent_reason: string
  category: string
  channel: string
  owner: string
  title: string
  summary: string
  source_name: string
  import_date: string
  state: HoState
  seat_id: string | null
  round_id: string | null
  delivered_at: string | null
  registered_at: string | null
  register_result: { conclusion: string; note: string; operator: string; client_ts?: string; registered_via?: string } | null
  archive_at: string | null
  archive_note: string | null
  conflict: boolean
  follow_up_party: 'center' | 'field' | null
  follow_up_reason: string | null
  eligible_party: string
}

export interface HoWindowSummary {
  window_id: string
  name: string
  seq_start: number
  seq_end: number
  total: number
  urgent: number
  blurb: string
  chunk_size: number
  total_chunks: number
  acked_chunks: number
  delivered_count: number
  seat_delivered: number
  active_round: HoRound | null
}

export interface HoRound {
  round_id: string
  seat_id: string
  window_id: string
  status: 'open' | 'completed' | 'abandoned'
  created_at: string
  updated_at: string
  completed_at: string | null
  note: string | null
}

export interface HoProgress {
  round_id: string
  seat_id: string
  window_id: string
  status: string
  chunk_size: number
  total_chunks: number
  acked_chunks: number[]
  acked_chunk_count: number
  persisted_nos: string[]
  persisted_count: number
  next_chunk_index: number
  complete: boolean
}

export interface HoChunk {
  window_id: string
  round_id: string
  chunk_index: number
  chunk_size: number
  seq_start: number
  seq_end: number
  items: HoItem[]
  next_chunk_index: number | null
  total_chunks: number
}

export interface HoScope {
  shift_id: string
  shift_date: string
  scope_total: number
  device_retention_cap: number
  chunk_size: number
  round_window_limit: number
  windows: HoWindowSummary[]
  totals: Record<string, number>
  per_seat_retention: { seat_id: string; retained: number; cap: number; cap_respected: boolean }[]
  seat: { seat_id: string; retained_server_confirmed: number; cap: number; cap_respected: boolean } | null
}

export interface HoEvent {
  id: number
  ts: string
  kind: string
  seat_id: string | null
  round_id: string | null
  window_id: string | null
  orig_no: string | null
  detail: string
}

export interface Reconcile {
  shift_id: string
  scope_total: number
  center_total: number
  export_rows: number
  page_rows: number
  matched: boolean
  device_cap: number
  reached_device: number
  not_on_device: number
  conflicts: number
  per_seat_retention: { seat_id: string; retained: number; cap: number; cap_respected: boolean }[]
  invariant: Record<string, boolean>
  conflict_rows: { orig_no: string; follow_up_party: string | null; follow_up_reason: string | null; seat_id: string | null }[]
}

export interface RegisterOutcome {
  ok: boolean
  message: string
  conflict?: boolean
  follow_up_party?: string | null
  code?: string
  eligible_party?: string
  item?: HoItem
}

async function hoFetch<T>(path: string, init?: RequestInit, seatId?: string): Promise<T> {
  if (drillOffline) {
    throw new Error('演练断网中：请求未发出，登记已存入设备待回写队列')
  }
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  if (seatId) headers['X-Seat-Id'] = seatId
  const response = await request(path, { ...init, headers: { ...headers, ...(init?.headers ?? {}) } })
  const body = await response.json().catch(() => ({}))
  if (!response.ok) {
    const detail = (body as { detail?: unknown }).detail
    let message = `接口返回 ${response.status}`
    if (typeof detail === 'string') message = detail
    else if (detail && typeof detail === 'object') {
      const d = detail as { message?: string; code?: string }
      message = d.message || message
      const err = new Error(message) as Error & { code?: string; detail?: unknown }
      err.code = d.code
      err.detail = detail
      throw err
    }
    throw new Error(message)
  }
  return body as T
}

export function hoScope(seatId?: string) {
  const query = seatId ? `?seat_id=${encodeURIComponent(seatId)}` : ''
  return hoFetch<HoScope>(`/api/handover/scope${query}`, undefined, seatId)
}

export function hoListItems(params: Record<string, string | number | undefined> = {}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value))
  }
  const qs = query.toString()
  return hoFetch<{ items: HoItem[]; total: number; page: number; size: number }>(
    `/api/handover/items${qs ? `?${qs}` : ''}`,
  )
}

export function hoCreateRound(seatId: string, windowId: string) {
  return hoFetch<{ ok: boolean; round: HoRound; progress: HoProgress }>(
    '/api/handover/rounds',
    { method: 'POST', body: JSON.stringify({ seat_id: seatId, window_id: windowId }) },
    seatId,
  )
}

export function hoEndRound(roundId: string) {
  return hoFetch<{ ok: boolean; round: HoRound }>(
    `/api/handover/rounds/${roundId}/end`,
    { method: 'POST' },
  )
}

export function hoProgress(roundId: string) {
  return hoFetch<HoProgress>(`/api/handover/rounds/${roundId}/progress`)
}

export function hoChunk(windowId: string, roundId: string, chunkIndex: number) {
  return hoFetch<HoChunk>(
    `/api/handover/windows/${windowId}/chunks?round_id=${encodeURIComponent(roundId)}&chunk_index=${chunkIndex}`,
  )
}

export function hoAck(payload: { round_id: string; chunk_index: number; persisted_nos: string[] }) {
  return hoFetch<{
    ok: boolean
    chunk_index: number
    persisted_count: number
    delivered_now: number
    acked_chunk_count: number
    total_chunks: number
    complete: boolean
  }>('/api/handover/ack', { method: 'POST', body: JSON.stringify(payload) })
}

export function hoRegister(seatId: string, origNo: string, result: { conclusion: string; note: string; operator?: string; offline?: boolean }) {
  return hoFetch<RegisterOutcome>(
    '/api/handover/register',
    { method: 'POST', body: JSON.stringify({ seat_id: seatId, orig_no: origNo, result }) },
    seatId,
  )
}

export function hoWriteback(
  seatId: string,
  results: { orig_no: string; result: { conclusion: string; note: string; operator?: string; offline?: boolean }; client_ts?: string }[],
) {
  return hoFetch<{
    ok: boolean
    accepted: number
    conflicts: { orig_no: string; follow_up_party: string | null; message: string }[]
    results: { orig_no: string; ok: boolean; message: string; conflict?: boolean; follow_up_party?: string | null; code?: string }[]
  }>('/api/handover/writeback', { method: 'POST', body: JSON.stringify({ seat_id: seatId, results }) }, seatId)
}

export function hoLateArchive(origNo: string, note: string, operator = '中心值班') {
  return hoFetch<{ ok: boolean; message: string; item: HoItem }>(
    `/api/handover/items/${encodeURIComponent(origNo)}/late-archive`,
    { method: 'POST', body: JSON.stringify({ note, operator }) },
  )
}

export function hoResolveConflict(origNo: string, decision: 'accept_field' | 'accept_archive', note?: string) {
  return hoFetch<{ ok: boolean; message: string; item: HoItem }>(
    `/api/handover/conflicts/${encodeURIComponent(origNo)}/resolve`,
    { method: 'POST', body: JSON.stringify({ decision, note }) },
  )
}

export function hoReconcile() {
  return hoFetch<Reconcile>('/api/handover/reconcile')
}

export function hoEvents(limit = 80) {
  return hoFetch<{ events: HoEvent[] }>(`/api/handover/events?limit=${limit}`)
}

export function hoReset() {
  return hoFetch<{ ok: boolean; message: string; items: number; windows: number }>(
    '/api/handover/reset',
    { method: 'POST', body: JSON.stringify({ confirm: true }) },
  )
}

export function hoExportUrl() {
  return '/api/handover/export'
}

export async function downloadHandoverCsv(): Promise<void> {
  const response = await request(hoExportUrl())
  if (!response.ok) throw new Error('交班清单导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `handover-${HANDOVER_SHIFT}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}
