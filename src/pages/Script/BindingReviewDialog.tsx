import { Alert, Button, Collapse, Empty, Modal, Segmented, Space, Spin, Tag } from 'antd'
import { useEffect, useState } from 'react'
import { scriptApi, type ScriptBindingReviewItem, type ScriptBindingReviewResult, type ScriptBindingReviewStatus } from '../../services/api'

const STATUS = {
  issues: { label: '存在问题', color: 'error' },
  review: { label: '待确认', color: 'warning' },
  clear: { label: '通过', color: 'success' },
} as const

const USE_LABELS: Record<string, string> = { board: '板卡烧录', os: '操作系统安装', hybrid: '混合协同' }
const FIELD_LABELS: Record<string, string> = {
  content: '脚本正文', type: '脚本类型', status: '脚本状态', task_type: '任务用途',
  associated_board: '关联板卡', associated_burner: '关联设备', associated_ide: '关联 IDE',
  default_config_json: '默认参数',
}
const CONFIG_LABELS = { missing: '未配置', skipped: '已跳过', invalid: '格式有误', valid: '格式通过' } as const

type FilterValue = 'all' | ScriptBindingReviewStatus
type ReviewState = { status: 'loading' } | { status: 'error'; error: string } | { status: 'ready'; report: ScriptBindingReviewResult }

function BindingDetails({ item }: { item: ScriptBindingReviewItem }) {
  const entries = [
    ...item.boards.map(row => ({
      category: '关联板卡', binding: row.binding,
      detail: row.matched === null ? '未复核目录' : `匹配 ${row.matched} 项`,
    })),
    ...item.burners.map(row => ({
      category: '关联设备', binding: row.binding,
      detail: row.matched === null ? '未复核目录' : `匹配 ${row.matched} 项，启用 ${row.enabled ?? 0} 项`,
    })),
  ]

  return (
    <Space direction="vertical" size={10} style={{ width: '100%' }}>
      <Space size={[6, 6]} wrap>
        <Tag>{item.script_source === 'system' ? '内置脚本' : '自定义脚本'}</Tag>
        <Tag>{USE_LABELS[item.task_type] || '其他用途'}</Tag>
        <Tag>默认参数 {CONFIG_LABELS[item.config_state]}</Tag>
      </Space>
      {item.issues.length ? (
        <ul style={{ margin: 0, paddingInlineStart: 20 }}>
          {item.issues.map((issue, index) => (
            <li key={`${issue.code}-${index}`} style={{ paddingBlock: 3, overflowWrap: 'anywhere' }}>
              <Tag color={issue.severity === 'error' ? 'error' : 'warning'}>{FIELD_LABELS[issue.field] || '配置'}</Tag>
              {issue.binding ? `「${issue.binding}」` : ''}{issue.message}
            </li>
          ))}
        </ul>
      ) : <span>当前检查项没有发现配置问题。</span>}
      {entries.length > 0 && (
        <dl style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 2fr) minmax(0, 1fr)', gap: '4px 12px', margin: 0 }}>
          {entries.map(row => (
            <div key={`${row.category}:${row.binding}`} style={{ display: 'contents' }}>
              <dt style={{ overflowWrap: 'anywhere' }}>{row.category}「{row.binding}」</dt>
              <dd style={{ margin: 0 }}>{row.detail}</dd>
            </div>
          ))}
        </dl>
      )}
    </Space>
  )
}

function ReviewResults({ report }: { report: ScriptBindingReviewResult }) {
  const [filter, setFilter] = useState<FilterValue>('all')
  const visible = report.results.filter(row => filter === 'all' || row.status === filter)
  const unchecked = [
    !report.checks.board_catalog && '板卡目录',
    !report.checks.burner_catalog && '设备目录',
  ].filter(Boolean)

  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      {unchecked.length > 0 && <Alert type="info" showIcon message={`当前权限下未复核${unchecked.join('、')}。`} />}
      {report.missing_ids.length > 0 && <Alert type="warning" showIcon message={`有 ${report.missing_ids.length} 个脚本在复核时已不存在。`} />}
      <Segmented<FilterValue>
        aria-label="复核结果筛选"
        value={filter}
        options={[
          { value: 'all', label: `全部 ${report.results.length}` },
          { value: 'issues', label: `存在问题 ${report.summary.issues}` },
          { value: 'review', label: `待确认 ${report.summary.review}` },
          { value: 'clear', label: `通过 ${report.summary.clear}` },
        ]}
        onChange={setFilter}
      />
      {visible.length ? (
        <Collapse
          defaultActiveKey={report.results.length === 1 ? [String(report.results[0].id)] : []}
          items={visible.map(row => ({
            key: String(row.id),
            label: <Space wrap><span>{row.name}</span><Tag color={STATUS[row.status].color}>{STATUS[row.status].label}</Tag></Space>,
            children: <BindingDetails item={row} />,
          }))}
        />
      ) : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有符合筛选条件的脚本" />}
    </Space>
  )
}

export default function BindingReviewDialog({ scriptIds, onClose }: { scriptIds: number[]; onClose: () => void }) {
  const [state, setState] = useState<ReviewState>({ status: 'loading' })
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    setState({ status: 'loading' })
    void scriptApi.reviewBindings(scriptIds, controller.signal).then(response => {
      if (controller.signal.aborted) return
      if (response.code !== 0 || !response.data) throw new Error('review result missing')
      setState({ status: 'ready', report: response.data })
    }).catch(error => {
      if (controller.signal.aborted) return
      const detail = error?.response?.data?.detail
      setState({ status: 'error', error: typeof detail === 'string' ? detail : '脚本复核失败，请重试。' })
    })
    return () => controller.abort()
  }, [scriptIds, retry])

  return (
    <Modal className="pcids-modal pcids-modal--wide" title="脚本绑定复核" open onCancel={onClose} footer={null}>
      {state.status === 'loading' && <div role="status" style={{ padding: '24px 0', textAlign: 'center' }}><Spin /> 正在检查已保存的脚本</div>}
      {state.status === 'error' && <Alert type="error" showIcon message={state.error}
        action={<Button onClick={() => setRetry(value => value + 1)}>重试</Button>} />}
      {state.status === 'ready' && <ReviewResults report={state.report} />}
    </Modal>
  )
}
