import { useRef, useState } from 'react'

const stageLabels: Record<string, string> = {
  runtime_prepare: '任务和制品准备',
  dispatch: '执行计划',
  selection: '任务资源选择',
  environment: '执行环境检查',
  connection: '连接准备',
  prepare: '脚本和参数准备',
  precheck: '执行前检查',
  artifact: '制品摘要计算',
  firmware_address: '固件地址检查',
  integrity: '制品完整性',
  consistency: '版本一致性',
  execution: '脚本或适配器执行',
  'agent-script': 'Agent 脚本执行',
  'burner-environment': '烧录器环境检查',
  'target-check': '板卡型号检查',
  'write-verify': '写入后校验',
  retry: '重试处理',
  rollback: '回滚处理',
  'ssh-connect': 'SSH 连接',
  'ssh-upload': 'SSH 制品下发',
  'ssh-command': 'SSH 命令执行',
  'sylix-precheck': '翼辉目录检查',
  'sylix-upload': '翼辉安装包下发',
  'sylix-autostart': '翼辉应用启动配置',
  'hybrid-config': '混合协同配置',
  'hybrid-ftp-upload': '混合协同 FTP 上传',
  'hybrid-serial-login': '串口登录',
  'hybrid-serial-script': '串口脚本执行',
  'hybrid-sylixos-probe': '翼辉板卡信息检查',
  'hybrid-tftp-pmon': 'PMON 烧写流程',
  'hybrid-tftp-server': 'TFTP 服务',
  'hybrid-tftp-stage': 'TFTP 文件准备',
  'hybrid-upload-artifact': '混合协同制品下发',
}

const statusLabels = {
  success: '完成',
  failed: '失败',
  timeout: '超时',
  skipped: '跳过',
  warning: '提示',
  unconfirmed: '结束未观测',
  terminated: '终止',
} as const

type TraceStatus = keyof typeof statusLabels

type Phase = {
  stage: string
  status: TraceStatus
  start_ms: number
  duration_ms: number | null
}

type StageTiming = { samples: number; total_ms: number }

type TraceGroup = {
  attempt: number
  outcome: TraceStatus | null
  start_ms: number
  observed_ms: number
  omitted_phases: number
  phase_counts: Partial<Record<TraceStatus, number>>
  stage_timings: Record<string, StageTiming> | null
  longest_phase: Phase | null
  phases: Phase[]
}

type ExecutionTrace = {
  schema_version: 1
  outcome: TraceStatus
  observed_ms: number
  attempt_count: number
  groups: TraceGroup[]
}

const alertStatuses = new Set<TraceStatus>(['failed', 'timeout', 'warning', 'unconfirmed', 'terminated'])
const MAX_TRACE_FILE_BYTES = 1024 * 1024

function parseObject(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0
}

function isStatus(value: unknown): value is TraceStatus {
  return typeof value === 'string' && Object.prototype.hasOwnProperty.call(statusLabels, value)
}

function hasStage(stage: string) {
  return Object.prototype.hasOwnProperty.call(stageLabels, stage)
}

function readPhase(input: unknown): Phase | null {
  const row = parseObject(input)
  if (!row || typeof row.stage !== 'string' || !hasStage(row.stage)) return null
  if (!isStatus(row.status) || !isCount(row.start_ms)) return null
  if (row.duration_ms !== null && !isCount(row.duration_ms)) return null
  return { stage: row.stage, status: row.status, start_ms: row.start_ms, duration_ms: row.duration_ms }
}

function readStageTimings(value: unknown): TraceGroup['stage_timings'] {
  const object = parseObject(value)
  if (!object) return null
  const timings: Record<string, StageTiming> = {}
  for (const [stage, entry] of Object.entries(object)) {
    const timing = parseObject(entry)
    if (!hasStage(stage) || !timing || !isCount(timing.samples) || timing.samples === 0 || !isCount(timing.total_ms)) {
      return null
    }
    timings[stage] = { samples: timing.samples, total_ms: timing.total_ms }
  }
  return timings
}

function readGroup(input: unknown): TraceGroup | null {
  const row = parseObject(input)
  if (!row || !isCount(row.attempt) || !isCount(row.start_ms) || !isCount(row.observed_ms)) return null
  if (!isCount(row.omitted_phases) || !Array.isArray(row.phases)) return null
  const phaseCounts: TraceGroup['phase_counts'] = {}
  for (const [status, count] of Object.entries(parseObject(row.phase_counts) || {})) {
    if (isStatus(status) && isCount(count)) phaseCounts[status] = count
  }
  const phases = row.phases.map(readPhase)
  if (phases.some(phase => phase === null)) return null
  return {
    attempt: row.attempt,
    outcome: isStatus(row.outcome) ? row.outcome : null,
    start_ms: row.start_ms,
    observed_ms: row.observed_ms,
    omitted_phases: row.omitted_phases,
    phase_counts: phaseCounts,
    stage_timings: readStageTimings(row.stage_timings),
    longest_phase: readPhase(row.longest_phase),
    phases: phases.filter((phase): phase is Phase => phase !== null),
  }
}

function readTrace(input: unknown): ExecutionTrace | null {
  const row = parseObject(input)
  if (!row || row.schema_version !== 1 || !isStatus(row.outcome)) return null
  if (!isCount(row.observed_ms) || !isCount(row.attempt_count) || !Array.isArray(row.groups)) return null
  const groups = row.groups.map(readGroup).filter((group): group is TraceGroup => group !== null)
  if (groups.length !== row.groups.length || new Set(groups.map(group => group.attempt)).size !== groups.length) return null
  return {
    schema_version: 1,
    outcome: row.outcome,
    observed_ms: row.observed_ms,
    attempt_count: row.attempt_count,
    groups,
  }
}

function formatDuration(value: number | null) {
  if (value === null) return '—'
  if (value < 1000) return `${value} 毫秒`
  if (value < 60000) return `${(value / 1000).toFixed(2)} 秒`
  return `${Math.floor(value / 60000)} 分 ${Math.floor(value / 1000) % 60} 秒`
}

function timingsFor(group: TraceGroup) {
  if (group.stage_timings !== null) return group.stage_timings
  if (group.omitted_phases) return null
  const timings: Record<string, StageTiming> = {}
  for (const phase of group.phases) {
    if (phase.duration_ms === null) continue
    const timing = timings[phase.stage] ?? { samples: 0, total_ms: 0 }
    timing.samples += 1
    timing.total_ms += phase.duration_ms
    timings[phase.stage] = timing
  }
  return timings
}

function compareTraces(current: ExecutionTrace, baseline: ExecutionTrace) {
  const reference = new Map(baseline.groups.map(group => [group.attempt, group]))
  return current.groups.flatMap(group => {
    const previous = reference.get(group.attempt)
    if (!previous) return []
    const newTimings = timingsFor(group)
    const oldTimings = timingsFor(previous)
    if (newTimings === null || oldTimings === null) return []

    const rows = Object.keys(newTimings).filter(stage => oldTimings[stage]).map(stage => {
      const before = oldTimings[stage]
      const after = newTimings[stage]
      return { stage, before, after, difference: after.total_ms - before.total_ms }
    })
    rows.sort((a, b) => Math.abs(b.difference) - Math.abs(a.difference))
    return rows.length ? [{ attempt: group.attempt, rows }] : []
  })
}

function downloadTrace(trace: ExecutionTrace, taskName: string) {
  const stem = taskName.replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 60) || 'task'
  const file = new Blob([JSON.stringify({ task_ref: taskName, ...trace }, null, 2) + '\n'], { type: 'application/json;charset=utf-8' })
  const url = URL.createObjectURL(file)
  const link = document.createElement('a')
  link.href = url
  link.download = `${stem}-execution-trace.json`
  document.body.append(link)
  link.click()
  link.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function TraceComparison({ trace }: { trace: ExecutionTrace }) {
  const generation = useRef(0)
  const [reference, setReference] = useState<{ filename: string; trace: ExecutionTrace } | null>(null)
  const [error, setError] = useState('')

  const loadReference = async (file: File) => {
    const request = ++generation.current
    setError('')
    setReference(null)
    if (file.size > MAX_TRACE_FILE_BYTES) {
      setError('诊断文件超过 1 MiB。')
      return
    }
    try {
      const previous = readTrace(JSON.parse(await file.text()))
      if (!previous) throw new Error('invalid trace')
      if (request === generation.current) setReference({ filename: file.name, trace: previous })
    } catch {
      if (request === generation.current) setError('无法读取诊断 JSON，请选择从过程诊断导出的文件。')
    }
  }

  const groups = reference ? compareTraces(trace, reference.trace) : []
  return (
    <section className="task-execution-trace__comparison" aria-label="诊断对比">
      <label>
        选择基准诊断 JSON
        <input
          type="file"
          accept=".json,application/json"
          onChange={(event) => {
            const file = event.currentTarget.files?.[0]
            if (file) void loadReference(file)
            event.currentTarget.value = ''
          }}
        />
      </label>
      {error && <p role="alert">{error}</p>}
      {reference && <p>基准文件 {reference.filename}</p>}
      {reference && !groups.length && <p>同轮次中没有可以对比的计时阶段。</p>}
      {groups.map(({ attempt, rows }) => (
        <section key={attempt} className="task-execution-trace__group">
          <h4>{attempt ? `第 ${attempt} 次执行耗时对比` : '执行前准备耗时对比'}</h4>
          <table>
            <thead>
              <tr><th scope="col">阶段</th><th scope="col">基准</th><th scope="col">本次</th><th scope="col">本次减基准</th></tr>
            </thead>
            <tbody>
              {rows.map(({ stage, before, after, difference }) => (
                <tr key={stage}>
                  <th scope="row">{stageLabels[stage]}</th>
                  <td>{formatDuration(before.total_ms)}（{before.samples} 段）</td>
                  <td>{formatDuration(after.total_ms)}（{after.samples} 段）</td>
                  <td>{difference < 0 ? '−' : difference > 0 ? '+' : ''}{formatDuration(Math.abs(difference))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      ))}
    </section>
  )
}

export default function TaskExecutionTrace({ value, taskName }: { value: unknown; taskName: string }) {
  const [alertsOnly, setAlertsOnly] = useState(false)
  const trace = readTrace(value)
  if (!trace) return null

  const visibleGroups = trace.groups.map(group => ({
    group,
    phases: alertsOnly ? group.phases.filter(phase => alertStatuses.has(phase.status)) : group.phases,
  }))
  const hasVisibleRows = visibleGroups.some(({ phases }) => phases.length > 0)
  const omitted = trace.groups.reduce((total, group) => total + group.omitted_phases, 0)

  return (
    <details className="task-execution-trace">
      <summary>过程诊断</summary>
      <div className="task-execution-trace__controls">
        <span>结果 {statusLabels[trace.outcome]} · 已观测 {formatDuration(trace.observed_ms)} · 执行 {trace.attempt_count} 次</span>
        <label>
          <input type="checkbox" checked={alertsOnly} onChange={event => setAlertsOnly(event.target.checked)} />
          仅看异常和提示
        </label>
        <button type="button" onClick={() => downloadTrace(trace, taskName)}>导出诊断 JSON</button>
      </div>
      {omitted > 0 && <p>已省略 {omitted} 条中间阶段记录，各轮最长耗时仍按完整阶段记录计算。</p>}
      {!hasVisibleRows && <p>当前筛选没有阶段记录。</p>}
      <div className="task-execution-trace__body">
        {visibleGroups.map(({ group, phases }) => phases.length > 0 && (
          <section key={group.attempt} className="task-execution-trace__group">
            <h4>{group.attempt ? `第 ${group.attempt} 次执行` : '执行前准备'}</h4>
            <p>
              已观测 {formatDuration(group.observed_ms)}
              {group.outcome && ` · ${statusLabels[group.outcome]}`}
              {group.longest_phase && ` · 最长计时阶段 ${stageLabels[group.longest_phase.stage]} ${formatDuration(group.longest_phase.duration_ms)}`}
            </p>
            <table>
              <thead>
                <tr><th scope="col">阶段</th><th scope="col">状态</th><th scope="col">距任务开始</th><th scope="col">耗时</th></tr>
              </thead>
              <tbody>
                {phases.map((phase, index) => (
                  <tr key={`${phase.stage}:${phase.start_ms}:${index}`}>
                    <th scope="row">{stageLabels[phase.stage]}</th>
                    <td data-status={phase.status}>{statusLabels[phase.status]}</td>
                    <td>{formatDuration(phase.start_ms)}</td>
                    <td>{formatDuration(phase.duration_ms)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
        ))}
      </div>
      <TraceComparison trace={trace} />
    </details>
  )
}
