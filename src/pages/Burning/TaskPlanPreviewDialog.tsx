import { Alert, Descriptions, Modal, Space, Table, Tag } from 'antd'
import type { TaskPlanPreview } from '../../services/api'

const SOURCE_NAMES = { auto: '自动选择', local: '本地副本', server: '服务端副本', codearts: 'CodeArts' } as const
const TRANSPORT_NAMES: Record<string, string> = {
  local: '本机烧录', agent: 'Agent 烧录', offline: '离线烧录', hybrid: 'TFTP 与串口',
  hdc: '鸿蒙 HDC', ftp: '翼辉 FTP', ssh: 'SSH 安装',
}
const STAGE_NAMES: Record<string, string> = {
  artifact: '制品准备', integrity: '完整性校验', version: '版本一致性', firmware_address: '固件地址规则',
  prepare_transport: '执行环境', execute: '任务执行', write_verify: '写入后校验', record: '执行履历', cleanup: '文件收尾',
}
const STAGE_STATUS = {
  ready: { label: '已确认', color: 'success' },
  pending: { label: '待执行', color: 'processing' },
  blocked: { label: '缺少条件', color: 'error' },
  skipped: { label: '跳过', color: 'default' },
} as const

export default function TaskPlanPreviewDialog({ plan, onClose }: { plan: TaskPlanPreview | null; onClose: () => void }) {
  if (!plan) return null
  const items = [
    { key: 'artifact', label: '制品', children: `${plan.artifact.name} · ${plan.artifact.version}` },
    { key: 'transport', label: '执行通道', children: TRANSPORT_NAMES[plan.transport] || plan.transport },
    { key: 'source', label: '拟用来源', children: SOURCE_NAMES[plan.source] },
    { key: 'timeout', label: '有效超时', children: `${plan.timeout_seconds} 秒` },
    { key: 'retry', label: '失败重试', children: `${plan.retries} 次` },
    { key: 'retention', label: '下载留存', children: plan.retain_artifact
      ? `留存到${plan.storage_mode === 'server' ? '服务端' : '本地'}` : '临时使用' },
    ...(plan.board_name ? [{ key: 'board', label: '板卡', children: plan.board_name }] : []),
    ...(plan.burner_name ? [{ key: 'burner', label: '烧录设备', children: plan.burner_name }] : []),
    ...(plan.script_name ? [{ key: 'script', label: '执行脚本', children: plan.script_name }] : []),
  ]
  return (
    <Modal open title="执行计划预览" className="pcids-modal pcids-modal--wide" footer={null} onCancel={onClose}>
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Alert
          type={plan.blocked_count ? 'warning' : 'info'}
          showIcon
          message={plan.blocked_count ? `当前配置有 ${plan.blocked_count} 项执行前置条件缺失。` : '任务配置已通过静态复核。'}
          description="设备连接、制品内容和任务结果以正式预检及执行结果为准。"
        />
        <Descriptions size="small" column={{ xs: 1, sm: 2 }} items={items} />
        <Space wrap aria-label="制品登记情况" size={[4, 4]}>
          {(['local', 'server', 'codearts'] as const).map(source => (
            <Tag key={source} color={plan.availability[source] ? 'success' : 'default'}>
              {SOURCE_NAMES[source]} {plan.availability[source] ? '可选' : '未就绪'}
            </Tag>
          ))}
        </Space>
        <Table<TaskPlanPreview['stages'][number]>
          size="small"
          rowKey="code"
          pagination={false}
          dataSource={plan.stages}
          columns={[
            { title: '阶段', dataIndex: 'code', render: (code: string) => STAGE_NAMES[code] || code },
            { title: '状态', dataIndex: 'status', render: (status: keyof typeof STAGE_STATUS) => (
              <Tag color={STAGE_STATUS[status].color}>{STAGE_STATUS[status].label}</Tag>
            ) },
            { title: '检查内容', dataIndex: 'description' },
          ]}
        />
      </Space>
    </Modal>
  )
}
