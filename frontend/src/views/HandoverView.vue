<template>
  <section class="page ho-page" :data-role="role" data-testid="handover-page">
    <header class="page-head">
      <div>
        <h2>交班分段列表 · 断网可继续办理</h2>
        <p class="page-desc">
          本次交班口径 {{ scope?.shift_id ?? 'JB-20261208' }}：交班范围 <strong>450 件</strong>，
          设备本地保留上限 <strong>200 件</strong>；两个数据窗口各有紧急件，一轮联机只够领取一个窗口。
          首批分块到达后即可按原号登记，断网期间结果存设备、联网回写交班清单。
        </p>
      </div>
      <div class="page-actions ho-role-bar">
        <div class="role-switch" role="tablist" aria-label="当前身份">
          <button
            v-for="r in roles"
            :key="r.key"
            type="button"
            class="btn"
            :class="{ primary: role === r.key }"
            :data-testid="`role-${r.key}`"
            @click="switchRole(r.key)"
          >
            {{ r.label }}
          </button>
        </div>
        <label class="seat-pick">
          <span>现场席位</span>
          <select v-model="seatId" data-testid="seat-select" @change="onSeatChange">
            <option value="SEAT-STORE-01">SEAT-STORE-01 · 门店坐席 A</option>
            <option value="SEAT-STORE-02">SEAT-STORE-02 · 门店坐席 B</option>
            <option value="SEAT-STORE-03">SEAT-STORE-03 · 门店坐席 C</option>
          </select>
        </label>
      </div>
    </header>

    <div v-if="toast" class="ho-toast" :class="{ error: toast.error }" data-testid="toast" role="status">
      {{ toast.text }}
    </div>

    <!-- 口径卡片 -->
    <div class="stat-row ho-stats">
      <article class="stat-card">
        <span class="stat-label">本次交班范围（中心口径）</span>
        <strong class="stat-value" data-testid="metric-scope-total">{{ scope?.scope_total ?? 450 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">设备本地保留上限</span>
        <strong class="stat-value" data-testid="metric-cap">{{ scope?.device_retention_cap ?? 200 }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">本机已保留（IndexedDB）</span>
        <strong class="stat-value" :class="{ 'over-cap': deviceCount > CAP }" data-testid="metric-device-count">{{ deviceCount }}/{{ CAP }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">中心仍在 / 已到设备</span>
        <strong class="stat-value" data-testid="metric-center-device">
          {{ scope?.totals.center ?? 450 }} / {{ scope?.totals.reached_device ?? 0 }}
        </strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">冲突待跟进（需指定方）</span>
        <strong class="stat-value" :class="{ 'over-cap': (scope?.totals.conflict ?? 0) > 0 }" data-testid="metric-conflicts">
          {{ scope?.totals.conflict ?? 0 }}
        </strong>
      </article>
    </div>

    <!-- 演练/连接控制 -->
    <div class="ho-drill-bar">
      <label class="ho-check">
        <input type="checkbox" :checked="drillOffline" data-testid="offline-toggle" @change="toggleDrillOffline" />
        <span>演练断网（浏览器侧拦截 handover 请求）</span>
      </label>
      <span class="ho-conn" :class="{ offline: !browserOnline || drillOffline }" data-testid="conn-state">
        {{ !browserOnline || drillOffline ? '● 断网：登记进入本机待回写队列' : '● 联机' }}
      </span>
      <button class="btn ghost" type="button" data-testid="refresh-all" @click="refreshAll">刷新口径与明细</button>
      <button class="btn ghost danger" type="button" data-testid="reset-scenario" @click="resetScenario">重置演练口径</button>
    </div>

    <!-- 两个可领取窗口 -->
    <section class="ho-section" aria-labelledby="windows-title">
      <h3 id="windows-title" class="ho-section-title">
        可领取的数据窗口
        <small>一轮联机仅绑定一个窗口；分块逐块确认，请求发出不等于整窗到达</small>
      </h3>
      <div class="ho-window-grid">
        <article
          v-for="w in scope?.windows ?? []"
          :key="w.window_id"
          class="ho-window-card"
          :data-testid="`window-card-${w.window_id}`"
          :data-window="w.window_id"
        >
          <header class="ho-window-head">
            <div>
              <h4>{{ w.name }} <span class="ho-range">{{ w.seq_start.toString().padStart(4, '0') }}–{{ w.seq_end.toString().padStart(4, '0') }}</span></h4>
              <p>{{ w.blurb }}</p>
            </div>
            <span class="ho-urgent-badge" :data-testid="`urgent-${w.window_id}`">紧急 {{ w.urgent }} 件</span>
          </header>

          <div class="ho-window-metrics">
            <span>窗口件数 <b>{{ w.total }}</b></span>
            <span>分块 <b>{{ w.total_chunks }}</b> × {{ w.chunk_size }} 件</span>
            <span>服务端已确认块 <b data-testid="`acked-chunks-${w.window_id}`">{{ claim[w.window_id].phase === 'idle' || claim[w.window_id].phase === 'done' ? w.acked_chunks : claim[w.window_id].chunkStatus ? Object.values(claim[w.window_id].chunkStatus).filter((s) => s === 'acked').length : w.acked_chunks }}/{{ w.total_chunks }}</b></span>
            <span>该窗已到设备 <b>{{ w.delivered_count }}</b></span>
          </div>

          <!-- 分块滚动进度：每块独立状态 -->
          <div class="ho-chunk-track" :data-testid="`chunk-track-${w.window_id}`">
            <button
              v-for="i in w.total_chunks"
              :key="i - 1"
              type="button"
              class="ho-chunk"
              :class="`is-${claim[w.window_id].chunkStatus[i - 1] || 'pending'}`"
              :data-testid="`chunk-${w.window_id}-${i - 1}`"
              :title="`第 ${i} 块（号段 ${chunkRange(w, i - 1)}）：${chunkLabel(claim[w.window_id].chunkStatus[i - 1])}`"
            >
              {{ i }}
            </button>
          </div>

          <p v-if="claim[w.window_id].error" class="ho-error" data-testid="claim-error">
            领取中断：{{ claim[w.window_id].error }}
            <span v-if="claim[w.window_id].checkpointNext !== null">（断点：第 {{ (claim[w.window_id].checkpointNext ?? 0) + 1 }} 块，已确认的块不会重复入账）</span>
          </p>
          <p v-if="claim[w.window_id].blockedTotal > 0" class="ho-warn" data-testid="quota-blocked">
            设备保留额度已满，{{ claim[w.window_id].blockedTotal }} 件分块已传输但未能写入本地保留区，
            仍计中心总量，不得作为离线可办行；回传办结并释放槽位后可继续保留。
          </p>
          <p v-if="claim[w.window_id].phase === 'done'" class="ho-ok" data-testid="claim-done">
            窗口分块已全部确认；本机保留以 IndexedDB 实际写入数为准（见下方保留区）。
          </p>

          <div class="ho-window-actions">
            <button
              type="button"
              class="btn primary"
              :data-testid="`claim-${w.window_id}`"
              :disabled="claim[w.window_id].phase === 'running'"
              @click="runClaim(w.window_id, false)"
            >
              {{ claim[w.window_id].phase === 'running' ? '正在分块领取…' : `领取${w.name}（开启本轮联机）` }}
            </button>
            <button
              v-if="claim[w.window_id].phase === 'interrupted'"
              type="button"
              class="btn"
              data-testid="resume-claim"
              @click="runClaim(w.window_id, true)"
            >
              恢复滚动领取
            </button>
            <button
              v-if="claim[w.window_id].phase === 'running'"
              type="button"
              class="btn ghost"
              :data-testid="`sim-interrupt-${w.window_id}`"
              @click="injectInterrupt(w.window_id)"
            >
              模拟下一块中断
            </button>
            <button
              v-if="(w.active_round && w.active_round.status === 'open') || (claim[w.window_id].roundId && (claim[w.window_id].phase === 'running' || claim[w.window_id].phase === 'interrupted'))"
              type="button"
              class="btn ghost"
              :data-testid="`end-round-${w.window_id}`"
              @click="endActiveRound(w.window_id)"
            >
              结束本轮
            </button>
          </div>
        </article>
      </div>
    </section>

    <div class="ho-two-col">
      <!-- 现场席位：本地保留 + 按原号登记 + 待回写队列 -->
      <section class="ho-section ho-device-panel" aria-labelledby="seat-title" data-testid="seat-panel">
        <h3 id="seat-title" class="ho-section-title">
          现场席位办理台
          <small>设备保留范围 = IndexedDB items（上限 200）；登记沿用交班原号</small>
        </h3>

        <div class="ho-retention">
          <div class="ho-retention-bar" data-testid="retention-meter" :aria-valuenow="deviceCount" aria-valuemax="CAP">
            <div class="ho-retention-fill" :style="{ width: `${Math.min(100, (deviceCount / CAP) * 100)}%` }" :class="{ full: deviceCount >= CAP }"></div>
          </div>
          <span data-testid="retention-text">本地保留 {{ deviceCount }}/{{ CAP }} 件</span>
          <button
            type="button"
            class="btn ghost ho-release-btn"
            data-testid="release-synced"
            :disabled="syncedCount === 0"
            @click="releaseSynced"
          >
            释放已回写办结件（{{ syncedCount }}）
          </button>
        </div>

        <form class="ho-register-form" data-testid="register-form" @submit.prevent="submitRegister">
          <label>
            <span>交班原号（按原号登记，不重新编号）</span>
            <input
              v-model="regOrigNo"
              list="retained-orig-nos"
              data-testid="orig-no-input"
              placeholder="例如 HB20261208-0007"
              required
            />
            <datalist id="retained-orig-nos">
              <option v-for="it in deviceItems" :key="it.orig_no" :value="it.orig_no">{{ it.title }}</option>
            </datalist>
          </label>
          <label>
            <span>办理结论</span>
            <select v-model="regConclusion" data-testid="register-conclusion">
              <option v-for="c in conclusions" :key="c" :value="c">{{ c }}</option>
            </select>
          </label>
          <label class="ho-note-field">
            <span>办理备注</span>
            <textarea v-model="regNote" data-testid="register-note" rows="2" placeholder="现场办理情况、核验材料等"></textarea>
          </label>
          <div class="ho-register-actions">
            <button type="submit" class="btn primary" data-testid="register-submit" :disabled="registering">
              {{ registering ? '写入设备…' : '按原号登记' }}
            </button>
            <button type="button" class="btn" data-testid="flush-outbox" :disabled="flushing || queuedCount === 0" @click="flushOutbox">
              立即回写交班清单（{{ queuedCount }}）
            </button>
          </div>
          <p class="ho-hint">
            首批分块（每块 25 件）写入本机后即可登记，不必等整个窗口领完；断网时登记先入 outbox，恢复联机后自动回写。
          </p>
        </form>

        <div class="ho-outbox" data-testid="outbox-panel">
          <h4>待回写队列 <span class="ho-count" data-testid="outbox-count">{{ queuedCount }}</span></h4>
          <div v-if="!outbox.length" class="ho-empty">暂无离线登记记录</div>
          <ul v-else class="ho-outbox-list">
            <li v-for="entry in outbox" :key="entry.id" :data-testid="`outbox-${entry.orig_no}`" :class="`is-${entry.status}`">
              <code>{{ entry.orig_no }}</code>
              <span>{{ entry.result.conclusion }}</span>
              <span class="ho-outbox-status">{{ outboxStatusLabel(entry.status) }}</span>
              <small v-if="entry.message">{{ entry.message }}</small>
            </li>
          </ul>
        </div>

        <h4 class="ho-subtitle">本机保留明细（{{ deviceItems.length }}）</h4>
        <div class="table-scroll ho-device-table">
          <table class="data-table">
            <thead>
              <tr><th>原号</th><th>窗口</th><th>紧急</th><th>类别</th><th>本机状态</th><th>操作</th></tr>
            </thead>
            <tbody>
              <tr v-for="it in deviceItems" :key="it.orig_no" :data-testid="`device-row-${it.orig_no}`">
                <td><code>{{ it.orig_no }}</code></td>
                <td>{{ it.window_name }}</td>
                <td><span v-if="it.urgent" class="ho-tag urgent">紧急</span><span v-else>—</span></td>
                <td>{{ it.category }}</td>
                <td>{{ deviceStatusLabel(it.local_status) }}</td>
                <td class="row-actions">
                  <button type="button" class="link" :data-testid="`device-register-${it.orig_no}`" @click="pickOrigNo(it.orig_no)">
                    登记
                  </button>
                  <button
                    v-if="it.local_status === 'synced'"
                    type="button"
                    class="link"
                    :data-testid="`release-${it.orig_no}`"
                    @click="releaseDeviceItem(it.orig_no)"
                  >
                    释放槽位
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>

      <!-- 中心 / 主管：交班清单明细与核对 -->
      <section class="ho-section ho-ledger-panel" aria-labelledby="ledger-title" data-testid="ledger-panel">
        <h3 id="ledger-title" class="ho-section-title">
          交班清单明细（中心口径 450 行）
          <small>现场席位与中心都可查明：已交付 / 仍在中心 / 哪一方有资格办理</small>
        </h3>

        <form class="filter-bar ho-ledger-filters" @submit.prevent="loadLedger(1)">
          <label class="filter-item">
            <span>窗口</span>
            <select v-model="fWindow" data-testid="filter-window">
              <option value="">全部窗口</option>
              <option value="W-FRONT">前窗</option>
              <option value="W-BACK">后窗</option>
            </select>
          </label>
          <label class="filter-item">
            <span>状态</span>
            <select v-model="fState" data-testid="filter-state">
              <option value="">全部状态</option>
              <option value="center">仍在中心</option>
              <option value="delivered">已交付到设备</option>
              <option value="field_registered">现场已登记</option>
              <option value="archived">中心已归档</option>
              <option value="conflict">冲突待跟进</option>
            </select>
          </label>
          <label class="filter-item">
            <span>跟进方</span>
            <select v-model="fFollow" data-testid="filter-follow">
              <option value="">全部</option>
              <option value="center">需中心跟进</option>
              <option value="field">需现场跟进</option>
            </select>
          </label>
          <label class="filter-item ho-keyword">
            <span>原号/摘要检索</span>
            <input v-model="fKeyword" data-testid="filter-keyword" placeholder="HB20261208-0007" />
          </label>
          <button class="btn primary" type="submit" data-testid="ledger-query">查询</button>
          <button class="btn ghost" type="button" data-testid="ledger-reset" @click="resetLedgerFilters">重置</button>
        </form>

        <div class="ho-archive-note">
          <span>中心迟到归档说明：</span>
          <input v-model="archiveNote" data-testid="archive-note" placeholder="来源系统迟到归档推送" />
        </div>

        <div class="table-scroll">
          <table class="data-table ho-ledger-table">
            <thead>
              <tr>
                <th>交班原号</th><th>窗口</th><th>紧急</th><th>事项</th><th>中心状态</th>
                <th>有资格办理方</th><th>交付席位</th><th>跟进</th><th>中心动作</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="it in ledger"
                :key="it.orig_no"
                :data-testid="`ho-row-${it.orig_no}`"
                :data-state="it.state"
                :data-follow-up="it.follow_up_party ?? ''"
              >
                <td><code>{{ it.orig_no }}</code></td>
                <td>{{ it.window_name }}<br /><small>{{ it.seq }}</small></td>
                <td><span v-if="it.urgent" class="ho-tag urgent">紧急</span><span v-else>普通</span></td>
                <td class="ho-summary-cell">{{ it.summary }}</td>
                <td><span class="ho-badge" :class="`state-${it.state}`" data-testid="row-state">{{ stateLabel(it.state) }}</span></td>
                <td data-testid="row-eligible">{{ eligibleLabel(it.eligible_party) }}</td>
                <td>{{ it.seat_id || '—' }}</td>
                <td>
                  <span v-if="it.follow_up_party" class="ho-tag follow" data-testid="row-followup">
                    需{{ it.follow_up_party === 'center' ? '中心' : '现场' }}跟进
                  </span>
                  <span v-else>—</span>
                  <small v-if="it.follow_up_reason" class="ho-follow-reason">{{ it.follow_up_reason }}</small>
                </td>
                <td class="row-actions ho-center-actions">
                  <button
                    v-if="!it.archive_at"
                    type="button"
                    class="link"
                    :data-testid="`late-archive-${it.orig_no}`"
                    @click="lateArchive(it)"
                  >
                    收到迟到归档
                  </button>
                  <template v-if="it.conflict">
                    <button type="button" class="link" data-testid="resolve-field" @click="resolve(it, 'accept_field')">
                      裁定以现场登记为准
                    </button>
                    <button type="button" class="link" data-testid="resolve-archive" @click="resolve(it, 'accept_archive')">
                      裁定以中心归档为准
                    </button>
                  </template>
                  <span v-else-if="it.archive_at" class="ho-muted">已归档 {{ it.archive_at }}</span>
                </td>
              </tr>
              <tr v-if="!ledger.length">
                <td colspan="9" class="empty-state">没有符合条件的交班件</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div class="ho-pager">
          <span data-testid="ledger-total">共 {{ ledgerTotal }} 行（本次交班口径 450）</span>
          <div>
            <button class="btn" type="button" data-testid="ledger-prev" :disabled="ledgerPage <= 1" @click="loadLedger(ledgerPage - 1)">上一页</button>
            <span>第 {{ ledgerPage }} / {{ ledgerPageCount }} 页</span>
            <button class="btn" type="button" data-testid="ledger-next" :disabled="ledgerPage >= ledgerPageCount" @click="loadLedger(ledgerPage + 1)">下一页</button>
          </div>
        </div>
      </section>
    </div>

    <!-- 主管核对 -->
    <section class="ho-section ho-supervisor-panel" data-testid="supervisor-panel">
      <div class="ho-section-head-row">
        <h3 class="ho-section-title">主管核对：导出与页面明细按本次交班口径对账</h3>
        <div class="page-actions">
          <button class="btn primary" type="button" data-testid="handover-export" @click="exportCsv">导出交班清单 CSV（450 行）</button>
          <button class="btn" type="button" data-testid="reconcile-refresh" @click="loadReconcile">重新核对</button>
        </div>
      </div>

      <div v-if="reconcile" class="ho-reconcile" data-testid="supervisor-reconcile">
        <div class="stat-row">
          <article class="stat-card"><span class="stat-label">中心总量（含未到设备）</span><strong class="stat-value" data-testid="rec-center-total">{{ reconcile.center_total }}</strong></article>
          <article class="stat-card"><span class="stat-label">导出明细行数</span><strong class="stat-value" data-testid="rec-export-rows">{{ reconcile.export_rows }}</strong></article>
          <article class="stat-card"><span class="stat-label">页面明细总行数</span><strong class="stat-value" data-testid="rec-page-rows">{{ reconcile.page_rows }}</strong></article>
          <article class="stat-card"><span class="stat-label">已到设备</span><strong class="stat-value" data-testid="rec-reached">{{ reconcile.reached_device }}</strong></article>
          <article class="stat-card"><span class="stat-label">未到设备（只计中心总量）</span><strong class="stat-value" data-testid="rec-not-device">{{ reconcile.not_on_device }}</strong></article>
        </div>
        <ul class="ho-invariant-list">
          <li :class="reconcile.matched ? 'ok' : 'bad'" data-testid="inv-count-match">
            {{ reconcile.matched ? '✓' : '✗' }} 导出 450 行与页面明细、交班范围一致
          </li>
          <li :class="reconcile.invariant.not_on_device_must_not_be_offline ? 'ok' : 'bad'" data-testid="inv-offline-gate">
            {{ reconcile.invariant.not_on_device_must_not_be_offline ? '✓' : '✗' }} 未到设备的行全部 offline_processable=false，不得变成可离线办理行
          </li>
          <li :class="reconcile.invariant.cap_respected_per_seat ? 'ok' : 'bad'" data-testid="inv-cap">
            {{ reconcile.invariant.cap_respected_per_seat ? '✓' : '✗' }} 每个席位本地保留均不超过 200 件上限
          </li>
        </ul>
        <div class="ho-seat-caps">
          <div v-for="s in reconcile.per_seat_retention" :key="s.seat_id" class="ho-seat-cap" :data-testid="`seat-cap-${s.seat_id}`">
            <span>{{ s.seat_id }}</span>
            <div class="ho-retention-bar small"><div class="ho-retention-fill" :style="{ width: `${Math.min(100, (s.retained / s.cap) * 100)}%` }"></div></div>
            <b>{{ s.retained }}/{{ s.cap }}</b>
            <span :class="s.cap_respected ? 'ho-ok-text' : 'ho-error-text'">{{ s.cap_respected ? '额度内' : '超额度' }}</span>
          </div>
          <p v-if="!reconcile.per_seat_retention.length" class="ho-empty">尚无席位确认保留</p>
        </div>
        <div v-if="reconcile.conflict_rows.length" class="ho-conflict-queue" data-testid="conflict-queue">
          <h4>需跟进事项（{{ reconcile.conflict_rows.length }}）</h4>
          <ul>
            <li v-for="c in reconcile.conflict_rows" :key="c.orig_no" :data-testid="`conflict-${c.orig_no}`">
              <code>{{ c.orig_no }}</code>
              <span class="ho-tag follow">需{{ c.follow_up_party === 'center' ? '中心' : '现场' }}跟进</span>
              <span>{{ c.follow_up_reason }}</span>
            </li>
          </ul>
        </div>
      </div>
      <p v-else class="ho-hint">切换到「主管核对」身份或点击「重新核对」后展示对账结果；导出的 CSV 为全量 450 行，状态与跟进方与页面明细一致。</p>
    </section>

    <!-- 事件流水：让传输/中断/回写/冲突都可追溯 -->
    <section class="ho-section" aria-labelledby="events-title">
      <h3 id="events-title" class="ho-section-title">交接事件流水 <small>分块请求、逐块确认、中断恢复、登记回写、迟到归档与冲突裁定</small></h3>
      <div class="ho-event-log" data-testid="event-log">
        <div v-for="ev in events" :key="ev.id" class="ho-event-row" :data-testid="`event-${ev.id}`">
          <time>{{ ev.ts }}</time>
          <span class="ho-event-kind" :class="`kind-${ev.kind}`">{{ eventKindLabel(ev.kind) }}</span>
          <code v-if="ev.orig_no">{{ ev.orig_no }}</code>
          <span v-if="ev.round_id" class="ho-event-round">{{ ev.round_id }}</span>
          <span class="ho-event-detail">{{ ev.detail }}</span>
        </div>
        <p v-if="!events.length" class="ho-empty">暂无事件</p>
      </div>
    </section>

    <footer class="page-foot">
      <span>交班口径 {{ scope?.shift_id ?? SHIFT_ID }} · 范围 450 · 设备上限 200 · 窗口 2</span>
      <span v-if="errorMessage" class="error-text" data-testid="page-error">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'

import {
  DEVICE_RETENTION_CAP,
  HANDOVER_SHIFT as SHIFT_ID,
  downloadHandoverCsv,
  hoAck,
  hoChunk,
  hoCreateRound,
  hoEndRound,
  hoEvents,
  hoLateArchive,
  hoListItems,
  hoProgress,
  hoReconcile,
  hoReset,
  hoResolveConflict,
  hoScope,
  hoWriteback,
  isDrillOffline,
  setDrillOffline,
  type HoEvent,
  type HoItem,
  type HoScope,
  type Reconcile,
} from '@/api/handover'
import {
  addOutboxEntry,
  clearDeviceData,
  getOutbox,
  getRetainedItems,
  kvDelete,
  kvGet,
  kvSet,
  markDeviceItemStatus,
  persistChunkItems,
  releaseRetained,
  updateOutboxEntry,
  type ClaimCheckpoint,
  type DeviceItem,
  type OutboxEntry,
} from '@/handover/device-db'

const CAP = DEVICE_RETENTION_CAP
const conclusions = ['已当场办结', '已登记并转后台', '已预约复联', '需补充材料']
const roles = [
  { key: 'seat', label: '现场席位' },
  { key: 'center', label: '中心值班' },
  { key: 'supervisor', label: '主管核对' },
] as const
type RoleKey = (typeof roles)[number]['key']

const role = ref<RoleKey>((localStorage.getItem('ho-role') as RoleKey) || 'seat')
const seatId = ref(localStorage.getItem('ho-seat-id') || 'SEAT-STORE-01')
const drillOffline = ref(localStorage.getItem('ho-drill-offline') === '1')
setDrillOffline(drillOffline.value)
const browserOnline = ref(navigator.onLine)

const scope = ref<HoScope | null>(null)
const deviceItems = ref<DeviceItem[]>([])
const outbox = ref<OutboxEntry[]>([])
const events = ref<HoEvent[]>([])
const reconcile = ref<Reconcile | null>(null)

const ledger = ref<HoItem[]>([])
const ledgerTotal = ref(0)
const ledgerPage = ref(1)
const ledgerSize = 50
const fWindow = ref('')
const fState = ref('')
const fFollow = ref('')
const fKeyword = ref('')
const archiveNote = ref('来源系统迟到归档推送（18:02 批次）')

const regOrigNo = ref('')
const regConclusion = ref(conclusions[0])
const regNote = ref('')
const registering = ref(false)
const flushing = ref(false)
const errorMessage = ref('')
const toast = ref<{ text: string; error: boolean } | null>(null)
let toastTimer: ReturnType<typeof setTimeout> | undefined
let pollTimer: ReturnType<typeof setInterval> | undefined

type ChunkPhase = 'pending' | 'fetching' | 'acked' | 'failed'
interface ClaimUi {
  phase: 'idle' | 'running' | 'interrupted' | 'done'
  roundId: string
  chunkStatus: Record<number, ChunkPhase>
  persistedTotal: number
  blockedTotal: number
  error: string
  checkpointNext: number | null
  simulateNext: boolean
}
function makeClaim(): ClaimUi {
  return { phase: 'idle', roundId: '', chunkStatus: {}, persistedTotal: 0, blockedTotal: 0, error: '', checkpointNext: null, simulateNext: false }
}
const claim = reactive<Record<string, ClaimUi>>({
  'W-FRONT': makeClaim(),
  'W-BACK': makeClaim(),
})

const queuedCount = computed(() => outbox.value.filter((o) => o.status === 'queued' || o.status === 'failed').length)
const syncedCount = computed(() => deviceItems.value.filter((it) => it.local_status === 'synced').length)
const ledgerPageCount = computed(() => Math.max(1, Math.ceil(ledgerTotal.value / ledgerSize)))
const deviceCount = computed(() => deviceItems.value.length)

function notify(text: string, error = false) {
  toast.value = { text, error }
  if (toastTimer) clearTimeout(toastTimer)
  toastTimer = setTimeout(() => (toast.value = null), 5200)
}

function stateLabel(state: string) {
  return { center: '仍在中心', delivered: '已交付到设备', field_registered: '现场已登记', archived: '中心已归档', conflict: '冲突待跟进' }[state] ?? state
}
function eligibleLabel(p: string) {
  if (p === 'center') return '中心'
  if (p === 'field') return '现场席位'
  if (p.startsWith('seat:')) return `现场席位 ${p.split(':')[1]}`
  return p
}
function deviceStatusLabel(s: DeviceItem['local_status']) {
  return { retained: '已保留·可离线办', queued: '已登记·待回写', synced: '已回写确认', conflict: '冲突·待中心跟进' }[s]
}
function outboxStatusLabel(s: OutboxEntry['status']) {
  return { queued: '待回写', syncing: '回写中', synced: '已回写', conflict: '冲突待跟进', failed: '回写失败' }[s]
}
function eventKindLabel(kind: string) {
  const map: Record<string, string> = {
    scenario_seeded: '口径初始化', round_started: '开启联机', round_resumed: '复用轮次', round_ended: '结束轮次',
    chunk_acked: '分块确认', claim_completed: '窗口领齐', field_registered: '现场登记', writeback_batch: '结果回写',
    writeback_conflict: '回写冲突', late_archive: '中心归档', late_archive_conflict: '迟到归档冲突',
    late_archive_duplicate: '重复归档', conflict_resolved: '冲突裁定', reset: '重置',
  }
  return map[kind] ?? kind
}
function chunkRange(w: HoScope['windows'][number], index: number) {
  const start = w.seq_start + index * w.chunk_size
  const end = Math.min(w.seq_end, start + w.chunk_size - 1)
  return `${start.toString().padStart(4, '0')}–${end.toString().padStart(4, '0')}`
}
function chunkLabel(s?: ChunkPhase) {
  return { pending: '待传输', fetching: '传输中', acked: '已逐块确认到达', failed: '中断/失败' }[s ?? 'pending']
}

// ------------------------------------------------------------- data refresh
async function refreshScope() {
  try {
    scope.value = await hoScope(seatId.value)
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '口径读取失败'
  }
}
async function refreshDevice() {
  deviceItems.value = await getRetainedItems()
  outbox.value = await getOutbox()
}
async function refreshEvents() {
  try {
    events.value = (await hoEvents(100)).events
  } catch {
    /* 事件流水失败不阻断主流程 */
  }
}
async function loadLedger(page = ledgerPage.value) {
  try {
    const result = await hoListItems({
      window_id: fWindow.value, state: fState.value, follow_up: fFollow.value,
      keyword: fKeyword.value, page, size: ledgerSize,
    })
    ledger.value = result.items
    ledgerTotal.value = result.total
    ledgerPage.value = page
  } catch (e) {
    notify(e instanceof Error ? e.message : '交班清单读取失败', true)
  }
}
async function loadReconcile() {
  try {
    reconcile.value = await hoReconcile()
  } catch (e) {
    notify(e instanceof Error ? e.message : '主管核对数据读取失败', true)
  }
}
async function refreshAll() {
  await Promise.all([refreshScope(), refreshDevice(), loadLedger(1), refreshEvents()])
  if (role.value === 'supervisor') await loadReconcile()
}

function switchRole(key: RoleKey) {
  role.value = key
  localStorage.setItem('ho-role', key)
  if (key === 'supervisor' && !reconcile.value) void loadReconcile()
  if (key === 'seat') void refreshDevice()
}
function onSeatChange() {
  localStorage.setItem('ho-seat-id', seatId.value)
  void refreshScope()
}
function toggleDrillOffline() {
  drillOffline.value = !drillOffline.value
  localStorage.setItem('ho-drill-offline', drillOffline.value ? '1' : '0')
  setDrillOffline(drillOffline.value)
  if (!drillOffline.value && browserOnline.value) void flushOutbox()
}
function resetLedgerFilters() {
  fWindow.value = ''
  fState.value = ''
  fFollow.value = ''
  fKeyword.value = ''
  void loadLedger(1)
}

// ------------------------------------------------------------- claim loop
async function saveCheckpoint(wid: string, cp: ClaimCheckpoint) {
  await kvSet(`checkpoint:${wid}`, cp)
}
async function recoverCheckpoints() {
  if (!scope.value) return
  for (const w of scope.value.windows) {
    const cp = await kvGet<ClaimCheckpoint>(`checkpoint:${w.window_id}`)
    if (!cp || cp.phase === 'completed') continue
    const ui = claim[w.window_id]
    ui.phase = 'interrupted'
    ui.roundId = cp.round_id
    ui.checkpointNext = cp.next_chunk_index
    try {
      const progress = await hoProgress(cp.round_id)
      progress.acked_chunks.forEach((i) => {
        ui.chunkStatus[i] = 'acked'
      })
      ui.checkpointNext = progress.next_chunk_index
    } catch {
      /* 轮次可能已被重置 */
    }
  }
}

function injectInterrupt(wid: string) {
  claim[wid].simulateNext = true
}

async function endActiveRound(wid: string) {
  const ui = claim[wid]
  const w = scope.value?.windows.find((x) => x.window_id === wid)
  const rid = ui.roundId || w?.active_round?.round_id
  if (!rid) return
  try {
    await hoEndRound(rid)
    notify(`已结束 ${wid === 'W-FRONT' ? '前窗' : '后窗'} 的本轮联机；可重新领取或恢复断点`)
    ui.phase = 'idle'
    ui.roundId = ''
    ui.error = ''
    ui.chunkStatus = {}
    ui.persistedTotal = 0
    ui.blockedTotal = 0
    ui.checkpointNext = null
    await kvDelete(`checkpoint:${wid}`)
    await refreshScope()
  } catch (e) {
    notify(e instanceof Error ? e.message : '结束轮次失败', true)
  }
}

async function runClaim(wid: string, resume: boolean) {
  const w = scope.value?.windows.find((x) => x.window_id === wid)
  if (!w) return
  const ui = claim[wid]
  ui.error = ''
  ui.phase = 'running'
  try {
    let roundId = ui.roundId
    let nextIndex = 0
    if (resume && ui.checkpointNext !== null) {
      nextIndex = ui.checkpointNext
    } else if (!resume) {
      ui.chunkStatus = {}
      ui.persistedTotal = 0
      ui.blockedTotal = 0
      let created
      try {
        created = await hoCreateRound(seatId.value, wid)
      } catch (e) {
        const err = e as Error & { code?: string }
        if (err.code === 'ONE_WINDOW_PER_ROUND') {
          // 该席位还有绑定另一个窗口的未结束轮次：把本卡复位，提示先恢复/结束另一轮。
          ui.phase = 'idle'
          ui.error = ''
          ui.checkpointNext = null
          notify(err.message || '一轮联机只能领取一个窗口', true)
          await refreshScope()
          return
        }
        throw e
      }
      roundId = created.round.round_id
      ui.roundId = roundId
      created.progress.acked_chunks.forEach((i) => {
        ui.chunkStatus[i] = 'acked'
      })
      nextIndex = created.progress.next_chunk_index
    }
    await saveCheckpoint(wid, { round_id: roundId, window_id: wid, seat_id: seatId.value, next_chunk_index: nextIndex, phase: 'claiming' })

    while (nextIndex < w.total_chunks) {
      if (ui.simulateNext) {
        ui.simulateNext = false
        ui.chunkStatus[nextIndex] = 'failed'
        throw new Error('演练注入：下一块传输在途中中断（已发出请求，但未取得完整分块与确认）')
      }
      ui.chunkStatus[nextIndex] = 'fetching'
      const chunk = await hoChunk(wid, roundId, nextIndex)
      const { persisted, blocked } = await persistChunkItems(chunk.items, CAP)
      ui.blockedTotal += blocked.length
      const ack = await hoAck({ round_id: roundId, chunk_index: nextIndex, persisted_nos: persisted })
      ui.chunkStatus[nextIndex] = 'acked'
      ui.persistedTotal += persisted.length
      nextIndex = chunk.next_chunk_index ?? nextIndex + 1
      ui.checkpointNext = nextIndex
      await saveCheckpoint(wid, { round_id: roundId, window_id: wid, seat_id: seatId.value, next_chunk_index: nextIndex, phase: 'claiming' })
      await refreshDevice()
      // 每块确认后刷新一次口径卡，让“已到设备”随确认增长，而不是请求发出即满。
      await refreshScope()
      if (ack.complete) break
    }

    ui.phase = 'done'
    ui.checkpointNext = null
    await kvDelete(`checkpoint:${wid}`)
    await Promise.all([refreshScope(), refreshDevice(), refreshEvents()])
    notify(`「${w.name}」${w.total_chunks} 个分块均已逐块确认；本机保留 ${deviceCount.value}/${CAP} 件，首批已可按原号登记`)
  } catch (e) {
    const message = e instanceof Error ? e.message : '领取中断'
    ui.phase = 'interrupted'
    ui.error = message
    // 把停在「传输中」的块明确标记为失败，已 ack 的块保持完成态。
    for (const [idx, status] of Object.entries(ui.chunkStatus)) {
      if (status === 'fetching') ui.chunkStatus[Number(idx)] = 'failed'
    }
    const firstPending = Array.from({ length: w.total_chunks }, (_, i) => i).find((i) => ui.chunkStatus[i] !== 'acked') ?? 0
    ui.checkpointNext = firstPending
    await saveCheckpoint(wid, { round_id: ui.roundId, window_id: wid, seat_id: seatId.value, next_chunk_index: firstPending, phase: 'interrupted' })
    await refreshEvents()
    notify(`领取中断：${message}。已确认的分块保留断点，可「恢复滚动领取」续传`, true)
  }
}

// ------------------------------------------------------------- register / outbox
function pickOrigNo(origNo: string) {
  regOrigNo.value = origNo
  document.querySelector('[data-testid="register-form"]')?.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

async function releaseDeviceItem(origNo: string) {
  await releaseRetained(origNo)
  await refreshDevice()
  notify(`已释放 ${origNo} 的本机保留槽位；中心交付与登记记录仍保留在交班清单`)
}

async function releaseSynced() {
  const synced = deviceItems.value.filter((it) => it.local_status === 'synced')
  for (const it of synced) await releaseRetained(it.orig_no)
  await refreshDevice()
  notify(`已释放 ${synced.length} 件已回写办结件的本机槽位，可继续领取后续窗口`)
}

async function submitRegister() {
  const no = regOrigNo.value.trim()
  if (!no) return
  const retained = deviceItems.value.some((it) => it.orig_no === no)
  if (!retained) {
    notify(`原号 ${no} 尚未写入本机保留区（未到设备），不能离线登记；请先领取对应窗口并确认分块到达`, true)
    return
  }
  registering.value = true
  errorMessage.value = ''
  try {
    await addOutboxEntry({
      seat_id: seatId.value,
      orig_no: no,
      result: {
        conclusion: regConclusion.value,
        note: regNote.value.trim(),
        operator: seatId.value,
        offline: !browserOnline.value || drillOffline.value,
      },
      client_ts: new Date().toISOString(),
    })
    regNote.value = ''
    await refreshDevice()
    if (browserOnline.value && !drillOffline.value) {
      await flushOutbox()
    } else {
      notify(`原号 ${no} 已在本机登记并进入待回写队列；恢复联机后自动回写交班清单`)
    }
  } catch (e) {
    notify(e instanceof Error ? e.message : '本机登记失败', true)
  } finally {
    registering.value = false
  }
}

async function flushOutbox() {
  const pending = outbox.value.filter((o) => o.status === 'queued' || o.status === 'failed')
  if (!pending.length || flushing.value) return
  flushing.value = true
  try {
    for (const entry of pending) await updateOutboxEntry(entry.id, { status: 'syncing' })
    const resp = await hoWriteback(
      seatId.value,
      pending.map((e) => ({ orig_no: e.orig_no, result: e.result, client_ts: e.client_ts })),
    )
    for (const entry of pending) {
      const r = resp.results.find((x) => x.orig_no === entry.orig_no)
      if (r?.ok && r.conflict) {
        await updateOutboxEntry(entry.id, { status: 'conflict', message: r.message, follow_up_party: r.follow_up_party ?? 'center' })
        await markDeviceItemStatus(entry.orig_no, 'conflict')
      } else if (r?.ok) {
        await updateOutboxEntry(entry.id, { status: 'synced', message: r.message })
        await markDeviceItemStatus(entry.orig_no, 'synced')
      } else {
        await updateOutboxEntry(entry.id, { status: 'failed', message: r?.message || '回写被拒绝' })
      }
    }
    await Promise.all([refreshDevice(), refreshScope(), loadLedger(ledgerPage.value), refreshEvents()])
    if (resp.conflicts.length) {
      notify(`回写 ${resp.accepted} 条；${resp.conflicts.length} 条与中心迟到归档冲突，交班清单已指出需中心跟进`, true)
      if (role.value === 'supervisor') await loadReconcile()
      else role.value = 'center'
    } else {
      notify(`办理结果已回写交班清单（${resp.accepted} 条）`)
    }
  } catch (e) {
    for (const entry of pending) await updateOutboxEntry(entry.id, { status: 'queued', message: '网络未送达，已留在本机队列' })
    await refreshDevice()
    notify(e instanceof Error ? e.message : '回写失败，登记仍保留在本机队列', true)
  } finally {
    flushing.value = false
  }
}

function onOnline() {
  browserOnline.value = true
  void flushOutbox()
}
function onOffline() {
  browserOnline.value = false
}

// ------------------------------------------------------------- center / supervisor actions
async function lateArchive(it: HoItem) {
  try {
    const resp = await hoLateArchive(it.orig_no, archiveNote.value || '中心收到迟到归档')
    notify(resp.message, resp.item.conflict)
    await Promise.all([refreshScope(), loadLedger(ledgerPage.value), refreshEvents()])
    if (role.value === 'supervisor') await loadReconcile()
  } catch (e) {
    notify(e instanceof Error ? e.message : '迟到归档失败', true)
  }
}

async function resolve(it: HoItem, decision: 'accept_field' | 'accept_archive') {
  try {
    const resp = await hoResolveConflict(it.orig_no, decision, '主管在核对页裁定')
    notify(resp.message)
    await Promise.all([refreshScope(), loadLedger(ledgerPage.value), refreshEvents(), loadReconcile()])
  } catch (e) {
    notify(e instanceof Error ? e.message : '冲突裁定失败', true)
  }
}

async function exportCsv() {
  try {
    await downloadHandoverCsv()
    notify('交班清单 CSV 已导出：全量 450 行，含状态、资格方与跟进方')
  } catch (e) {
    notify(e instanceof Error ? e.message : '导出失败', true)
  }
}

async function resetScenario() {
  if (!window.confirm('将清空两轮领取进度、本机保留区、待回写队列与冲突状态，并恢复 450 件初始交班口径。确定重置？')) return
  try {
    await hoReset()
    await clearDeviceData()
    for (const wid of ['W-FRONT', 'W-BACK']) {
      claim[wid] = makeClaim()
      await kvDelete(`checkpoint:${wid}`)
    }
    reconcile.value = null
    regOrigNo.value = ''
    await refreshAll()
    await loadReconcile()
    notify('演练口径已重置为 450 件 / 前窗 200 / 后窗 250 的初始状态')
  } catch (e) {
    notify(e instanceof Error ? e.message : '重置失败', true)
  }
}

onMounted(async () => {
  await refreshDevice()
  await refreshScope()
  await loadLedger(1)
  await refreshEvents()
  await recoverCheckpoints()
  if (role.value === 'supervisor') await loadReconcile()
  window.addEventListener('online', onOnline)
  window.addEventListener('offline', onOffline)
  pollTimer = setInterval(() => {
    void refreshEvents()
    if (role.value === 'supervisor') void loadReconcile()
  }, 8000)
})

onUnmounted(() => {
  window.removeEventListener('online', onOnline)
  window.removeEventListener('offline', onOffline)
  if (pollTimer) clearInterval(pollTimer)
  if (toastTimer) clearTimeout(toastTimer)
})

watch(role, () => {
  localStorage.setItem('ho-role', role.value)
})
</script>

<style scoped>
.ho-page { --ho-green: #175849; }
.ho-role-bar { gap: 10px; align-items: center; flex-wrap: wrap; }
.role-switch { display: inline-flex; border: 1px solid var(--border); border-radius: 8px; overflow: hidden; }
.role-switch .btn { border: 0; border-radius: 0; min-height: 38px; }
.seat-pick { display: flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
.seat-pick select { font: inherit; padding: 6px 8px; border: 1px solid #9eafa4; border-radius: 6px; }
.ho-toast { background: #173c32; color: #f1f8f4; padding: 10px 14px; border-radius: 8px; margin: 8px 0 14px; font-size: 13px; }
.ho-toast.error { background: #8a2420; }
.ho-stats .stat-value.over-cap { color: #b42318; }
.ho-drill-bar { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 10px 14px; margin: 12px 0 18px; font-size: 13px; }
.ho-check { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
.ho-conn { font-weight: 700; color: #175849; }
.ho-conn.offline { color: #b42318; }
.btn.danger { color: #b42318; border-color: #e3b4b0; }
.ho-section { background: transparent; margin: 22px 0; }
.ho-section-title { font-size: 18px; margin: 0 0 12px; color: #173c32; display: flex; align-items: baseline; gap: 10px; flex-wrap: wrap; }
.ho-section-title small { font-size: 12px; font-weight: 400; color: var(--muted); }
.ho-section-head-row { display: flex; justify-content: space-between; align-items: center; gap: 12px; flex-wrap: wrap; }
.ho-window-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 14px; }
.ho-window-card { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
.ho-window-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; }
.ho-window-head h4 { margin: 0; font-size: 18px; color: #173c32; }
.ho-range { font-family: 'IBM Plex Mono', monospace; font-size: 13px; color: var(--muted); font-weight: 400; }
.ho-window-head p { margin: 6px 0 0; font-size: 12.5px; color: var(--muted); line-height: 1.6; }
.ho-urgent-badge { flex: none; background: #fdecec; color: #b42318; border: 1px solid #f3c2bf; border-radius: 999px; padding: 4px 10px; font-size: 12px; font-weight: 700; }
.ho-window-metrics { display: flex; flex-wrap: wrap; gap: 8px 16px; font-size: 12.5px; color: var(--muted); }
.ho-window-metrics b { color: #173c32; font-family: 'IBM Plex Mono', monospace; }
.ho-chunk-track { display: flex; flex-wrap: wrap; gap: 6px; }
.ho-chunk { width: 34px; height: 30px; border-radius: 6px; border: 1px solid var(--border); background: #f4f7f4; color: var(--muted); font-size: 12px; cursor: pointer; padding: 0; }
.ho-chunk.is-fetching { background: #fff4e0; border-color: #d99a2b; color: #8a5a00; animation: ho-pulse 1s infinite; }
.ho-chunk.is-acked { background: #dce9cc; border-color: #9db88a; color: #163e32; font-weight: 700; }
.ho-chunk.is-failed { background: #fdecec; border-color: #d98b86; color: #b42318; font-weight: 700; }
@keyframes ho-pulse { 50% { opacity: 0.55; } }
.ho-error { color: #b42318; font-size: 12.5px; margin: 0; }
.ho-warn { color: #8a5a00; background: #fff7e6; border: 1px solid #ecd29a; border-radius: 8px; padding: 8px 10px; font-size: 12.5px; margin: 0; }
.ho-ok { color: #175849; background: #eef5ea; border: 1px solid #c4d8b8; border-radius: 8px; padding: 8px 10px; font-size: 12.5px; margin: 0; }
.ho-window-actions { display: flex; gap: 8px; flex-wrap: wrap; margin-top: auto; }
.ho-two-col { display: grid; grid-template-columns: minmax(380px, 1fr) minmax(480px, 1.35fr); gap: 16px; align-items: start; }
.ho-section > .ho-section-title { margin-top: 0; }
.ho-device-panel, .ho-ledger-panel, .ho-supervisor-panel { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px; }
.ho-retention { display: flex; align-items: center; gap: 12px; margin-bottom: 14px; font-size: 13px; font-weight: 700; color: #173c32; }
.ho-retention-bar { flex: 1; height: 14px; background: #e6ede7; border-radius: 999px; overflow: hidden; }
.ho-retention-bar.small { height: 10px; min-width: 120px; }
.ho-retention-fill { height: 100%; background: linear-gradient(90deg, #2f7d63, #175849); border-radius: 999px; transition: width 0.3s; }
.ho-retention-fill.full { background: linear-gradient(90deg, #d99a2b, #b42318); }
.ho-release-btn { min-height: 30px; padding: 4px 10px; font-size: 12px; white-space: nowrap; }
.ho-register-form { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; background: #f7faf6; border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
.ho-register-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.ho-register-form .ho-note-field { grid-column: 1 / -1; }
.ho-register-form input, .ho-register-form select, .ho-register-form textarea, .ho-archive-note input { font: inherit; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; background: #fff; color: #192e27; }
.ho-register-actions { grid-column: 1 / -1; display: flex; gap: 8px; flex-wrap: wrap; }
.ho-hint { grid-column: 1 / -1; font-size: 12px; color: var(--muted); margin: 0; line-height: 1.6; }
.ho-outbox { margin: 14px 0; }
.ho-outbox h4, .ho-subtitle { font-size: 14px; margin: 12px 0 8px; color: #173c32; }
.ho-count { display: inline-block; background: #175849; color: #fff; border-radius: 999px; font-size: 11px; padding: 1px 8px; }
.ho-empty { color: var(--muted); font-size: 13px; padding: 8px 0; }
.ho-outbox-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; max-height: 190px; overflow-y: auto; }
.ho-outbox-list li { display: grid; grid-template-columns: auto 1fr auto; gap: 4px 10px; align-items: center; border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12.5px; background: #fafcf9; }
.ho-outbox-list li small { grid-column: 1 / -1; color: var(--muted); }
.ho-outbox-status { font-size: 11.5px; font-weight: 700; }
.ho-outbox-list li.is-queued .ho-outbox-status, .ho-outbox-list li.is-failed .ho-outbox-status { color: #8a5a00; }
.ho-outbox-list li.is-synced .ho-outbox-status { color: #175849; }
.ho-outbox-list li.is-conflict .ho-outbox-status { color: #b42318; }
.ho-device-table { max-height: 340px; }
.ho-ledger-filters { margin: 0 0 10px; background: #f7faf6; }
.ho-ledger-filters .ho-keyword { flex: 1 1 180px; }
.ho-archive-note { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--muted); margin-bottom: 10px; flex-wrap: wrap; }
.ho-archive-note input { flex: 1; min-width: 220px; padding: 6px 8px; }
.ho-ledger-table { font-size: 12.5px; }
.ho-summary-cell { min-width: 220px; max-width: 320px; white-space: normal; line-height: 1.5; }
.ho-badge { display: inline-block; border-radius: 999px; padding: 2px 9px; font-size: 12px; font-weight: 700; white-space: nowrap; }
.state-center { background: #e8eefc; color: #244a9e; }
.state-delivered { background: #e6f4ec; color: #175849; }
.state-field_registered { background: #e3f0ff; color: #1d4e89; }
.state-archived { background: #eceff1; color: #455a64; }
.state-conflict { background: #fdecec; color: #b42318; }
.ho-tag { display: inline-block; border-radius: 6px; padding: 1px 7px; font-size: 11.5px; font-weight: 700; }
.ho-tag.urgent { background: #fdecec; color: #b42318; }
.ho-tag.follow { background: #fff1e0; color: #9a5b06; border: 1px solid #ecd29a; }
.ho-follow-reason { display: block; color: #8a4b00; max-width: 320px; white-space: normal; line-height: 1.5; margin-top: 3px; }
.ho-center-actions { flex-direction: column; align-items: flex-start; gap: 2px; }
.ho-muted { color: var(--muted); font-size: 11.5px; }
.ho-pager { display: flex; justify-content: space-between; align-items: center; margin-top: 10px; font-size: 13px; color: var(--muted); flex-wrap: wrap; gap: 8px; }
.ho-pager > div { display: flex; align-items: center; gap: 8px; }
.ho-reconcile .stat-row { margin-bottom: 12px; }
.ho-invariant-list { list-style: none; margin: 0 0 12px; padding: 0; display: grid; gap: 6px; }
.ho-invariant-list li { font-size: 13px; padding: 8px 12px; border-radius: 8px; border: 1px solid var(--border); background: #fafcf9; }
.ho-invariant-list li.ok { color: #175849; border-color: #c4d8b8; background: #f1f7ec; }
.ho-invariant-list li.bad { color: #b42318; border-color: #f3c2bf; background: #fdf3f2; }
.ho-seat-caps { display: grid; gap: 8px; margin: 10px 0; }
.ho-seat-cap { display: grid; grid-template-columns: 150px 1fr 70px 90px; gap: 10px; align-items: center; font-size: 12.5px; }
.ho-ok-text { color: #175849; font-weight: 700; }
.ho-error-text { color: #b42318; font-weight: 700; }
.ho-conflict-queue { border-top: 1px solid var(--border); padding-top: 10px; }
.ho-conflict-queue h4 { margin: 0 0 8px; font-size: 14px; color: #b42318; }
.ho-conflict-queue ul { list-style: none; margin: 0; padding: 0; display: grid; gap: 8px; }
.ho-conflict-queue li { display: flex; gap: 10px; align-items: flex-start; flex-wrap: wrap; font-size: 12.5px; background: #fdf6f5; border: 1px solid #f0d2cf; border-radius: 8px; padding: 8px 10px; }
.ho-event-log { background: #1e2b26; color: #dce9e2; border-radius: 10px; padding: 12px 14px; max-height: 320px; overflow-y: auto; font-size: 12.5px; }
.ho-event-row { display: grid; grid-template-columns: 140px auto auto auto 1fr; gap: 8px; align-items: baseline; padding: 4px 0; border-bottom: 1px solid rgb(255 255 255 / 8%); }
.ho-event-row time { color: #9db8a8; font-family: 'IBM Plex Mono', monospace; font-size: 11.5px; }
.ho-event-kind { background: #2f4a3f; border-radius: 5px; padding: 1px 7px; font-size: 11px; white-space: nowrap; }
.ho-event-kind.kind-chunk_acked { background: #2f6b4f; }
.ho-event-kind.kind-claim_completed { background: #1f7a4d; }
.ho-event-kind.kind-writeback_conflict, .ho-event-kind.kind-late_archive_conflict { background: #7a2e28; }
.ho-event-kind.kind-field_registered, .ho-event-kind.kind-writeback_batch { background: #2c4d7a; }
.ho-event-round { color: #8fb3a2; font-family: monospace; font-size: 11px; }
.ho-event-detail { color: #cfe0d6; line-height: 1.5; }
@media (max-width: 1100px) {
  .ho-two-col { grid-template-columns: 1fr; }
  .ho-event-row { grid-template-columns: 120px auto 1fr; }
  .ho-event-round { display: none; }
}
</style>
