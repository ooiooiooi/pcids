import { CheckCircleOutlined, CloseOutlined, DownloadOutlined, ExclamationCircleOutlined } from '@ant-design/icons'

export type DownloadSnapshot = {
  stage: 'connecting' | 'browser' | 'downloading' | 'saving' | 'transferring' | 'finalizing'
  received_bytes: number
  total_bytes: number | null
  estimated_total: boolean
}

export type RepositoryDownload = DownloadSnapshot & {
  id: string
  target: 'local' | 'server'
  filename: string
  status: 'active' | 'success' | 'error'
  detail?: string
}

const stages: Record<DownloadSnapshot['stage'], string> = {
  connecting: '正在连接 CodeArts',
  browser: '正在通过浏览器下载',
  downloading: '正在接收文件',
  saving: '正在保存文件',
  transferring: '正在传输到服务器',
  finalizing: '正在确认保存结果',
}

function formatTransferSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`
}

export default function DownloadProgressCard({ download, onDismiss }: {
  download: RepositoryDownload
  onDismiss: () => void
}) {
  const { status, stage, target, filename, detail, received_bytes: received, total_bytes: total, estimated_total: estimated } = download
  const active = status === 'active'
  const destination = target === 'server' ? '服务器' : '本地'
  const title = status === 'success' ? `已下载到${destination}` : status === 'error' ? '下载失败' : stages[stage]
  const Icon = status === 'success' ? CheckCircleOutlined : status === 'error' ? ExclamationCircleOutlined : DownloadOutlined
  const percent = active && total && (stage === 'downloading' || stage === 'saving')
    ? Math.min(99, Math.floor(received / total * 100)) : undefined
  const size = active && (received > 0 || percent !== undefined)
    ? `${formatTransferSize(received)}${total ? ` / ${estimated ? '预计 ' : ''}${formatTransferSize(total)}` : ''}`
    : ''
  const description = active ? filename : detail || filename

  return (
    <section className={`repository-download-card is-${status}`} aria-label={`下载到${destination}`}>
      <div className="repository-download-header">
        <Icon className="repository-download-icon" aria-hidden />
        <span className="repository-download-title" role="status">{title}</span>
        <span className="repository-download-file" title={description}>{description}</span>
        {size && <span className="repository-download-size">{size}</span>}
        {percent !== undefined && <span className="repository-download-percent">{percent}%</span>}
        {!active && (
          <button type="button" className="repository-download-dismiss" aria-label="关闭下载提示" onClick={onDismiss}>
            <CloseOutlined />
          </button>
        )}
      </div>
      {active && (
        <div className="repository-download-track" role="progressbar" aria-label={`下载到${destination}的进度`}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
          <span className={percent === undefined ? 'is-indeterminate' : undefined}
            style={percent === undefined ? undefined : { width: `${percent}%` }} />
        </div>
      )}
    </section>
  )
}
