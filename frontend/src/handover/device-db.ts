/** 门店设备本地保留区（IndexedDB）：
 * - items：已到设备、可断网办理的交班件，硬上限 DEVICE_RETENTION_CAP(200)；
 * - outbox：断网期间按原号登记、等待回写交班清单的办理结果；
 * - kv：领取断点（round/checkpoint）等恢复滚动所需的状态。
 */
import { DEVICE_RETENTION_CAP, type HoItem } from '@/api/handover'

const DB_NAME = 'ho-device-workbench'
const DB_VERSION = 1
export const STORE_ITEMS = 'items'
export const STORE_OUTBOX = 'outbox'
export const STORE_KV = 'kv'

export interface DeviceItem extends HoItem {
  local_status: 'retained' | 'queued' | 'synced' | 'conflict'
  stored_at: string
}

export interface OutboxEntry {
  id: string
  seat_id: string
  orig_no: string
  result: { conclusion: string; note: string; operator?: string; offline?: boolean }
  client_ts: string
  created_at: string
  status: 'queued' | 'syncing' | 'synced' | 'conflict' | 'failed'
  message?: string
  follow_up_party?: string | null
}

export interface ClaimCheckpoint {
  round_id: string
  window_id: string
  seat_id: string
  next_chunk_index: number
  updated_at?: string
  phase: 'claiming' | 'interrupted' | 'completed'
}

let dbPromise: Promise<IDBDatabase> | null = null

function openDb(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise
  dbPromise = new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION)
    req.onupgradeneeded = () => {
      const db = req.result
      if (!db.objectStoreNames.contains(STORE_ITEMS)) {
        const store = db.createObjectStore(STORE_ITEMS, { keyPath: 'orig_no' })
        store.createIndex('by-window', 'window_id')
        store.createIndex('by-local-status', 'local_status')
      }
      if (!db.objectStoreNames.contains(STORE_OUTBOX)) {
        db.createObjectStore(STORE_OUTBOX, { keyPath: 'id' })
      }
      if (!db.objectStoreNames.contains(STORE_KV)) {
        db.createObjectStore(STORE_KV, { keyPath: 'key' })
      }
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error || new Error('IndexedDB 打开失败'))
  })
  return dbPromise
}

function tx<T>(storeName: string, mode: IDBTransactionMode, run: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  return openDb().then(
    (db) =>
      new Promise<T>((resolve, reject) => {
        const txn = db.transaction(storeName, mode)
        const request = run(txn.objectStore(storeName))
        request.onsuccess = () => resolve(request.result)
        request.onerror = () => reject(request.error || new Error('本地存储操作失败'))
      }),
  )
}

export async function idbCount(storeName: string = STORE_ITEMS): Promise<number> {
  return tx<number>(storeName, 'readonly', (store) => store.count())
}

export async function idbGetAll<T>(storeName: string): Promise<T[]> {
  return tx<T[]>(storeName, 'readonly', (store) => store.getAll() as IDBRequest<T[]>)
}

export async function idbGet<T>(storeName: string, key: string): Promise<T | undefined> {
  return tx<T | undefined>(storeName, 'readonly', (store) => store.get(key) as IDBRequest<T | undefined>)
}

export async function idbPut(storeName: string, value: unknown): Promise<void> {
  await tx(storeName, 'readwrite', (store) => store.put(value))
}

export async function idbDelete(storeName: string, key: string): Promise<void> {
  await tx(storeName, 'readwrite', (store) => store.delete(key))
}

export async function idbClear(storeName: string): Promise<void> {
  await tx(storeName, 'readwrite', (store) => store.clear())
}

export async function kvSet(key: string, value: unknown): Promise<void> {
  await idbPut(STORE_KV, { key, value })
}

export async function kvGet<T>(key: string): Promise<T | undefined> {
  const row = await idbGet<{ key: string; value: T }>(STORE_KV, key)
  return row?.value
}

export async function kvDelete(key: string): Promise<void> {
  await idbDelete(STORE_KV, key)
}

/**
 * 把一块分块的件写入本地保留区，严格执行设备保留上限。
 * 返回实际持久化的原号与因额度不足被挡在保留区外的件（这些行不得成为离线可办行）。
 */
export async function persistChunkItems(
  items: HoItem[],
  cap: number = DEVICE_RETENTION_CAP,
): Promise<{ persisted: string[]; blocked: HoItem[] }> {
  const existing = await idbGetAll<DeviceItem>(STORE_ITEMS)
  const known = new Set(existing.map((it) => it.orig_no))
  let count = existing.length
  const persisted: string[] = []
  const blocked: HoItem[] = []
  const now = new Date().toISOString()
  for (const item of items) {
    if (known.has(item.orig_no)) {
      persisted.push(item.orig_no)
      continue
    }
    if (count >= cap) {
      blocked.push(item)
      continue
    }
    const deviceItem: DeviceItem = { ...item, local_status: 'retained', stored_at: now }
    await idbPut(STORE_ITEMS, deviceItem)
    known.add(item.orig_no)
    count += 1
    persisted.push(item.orig_no)
  }
  return { persisted, blocked }
}

export async function getRetainedItems(): Promise<DeviceItem[]> {
  return idbGetAll<DeviceItem>(STORE_ITEMS)
}

export async function getOutbox(): Promise<OutboxEntry[]> {
  const rows = await idbGetAll<OutboxEntry>(STORE_OUTBOX)
  return rows.sort((a, b) => a.created_at.localeCompare(b.created_at))
}

export async function addOutboxEntry(entry: Omit<OutboxEntry, 'id' | 'created_at' | 'status'>): Promise<OutboxEntry> {
  const full: OutboxEntry = {
    ...entry,
    id: `OB-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    created_at: new Date().toISOString(),
    status: 'queued',
  }
  await idbPut(STORE_OUTBOX, full)
  const deviceItem = await idbGet<DeviceItem>(STORE_ITEMS, entry.orig_no)
  if (deviceItem) {
    await idbPut(STORE_ITEMS, { ...deviceItem, local_status: 'queued' })
  }
  return full
}

export async function updateOutboxEntry(id: string, patch: Partial<OutboxEntry>): Promise<void> {
  const current = await idbGet<OutboxEntry>(STORE_OUTBOX, id)
  if (!current) return
  await idbPut(STORE_OUTBOX, { ...current, ...patch })
}

export async function markDeviceItemStatus(origNo: string, status: DeviceItem['local_status']): Promise<void> {
  const current = await idbGet<DeviceItem>(STORE_ITEMS, origNo)
  if (current) await idbPut(STORE_ITEMS, { ...current, local_status: status })
}

/** 回传成功并经中心确认后，释放已办结件的本地保留槽位（设备空间回收）。 */
export async function releaseRetained(origNo: string): Promise<void> {
  await idbDelete(STORE_ITEMS, origNo)
}

export async function clearDeviceData(): Promise<void> {
  await idbClear(STORE_ITEMS)
  await idbClear(STORE_OUTBOX)
  await idbClear(STORE_KV)
}
