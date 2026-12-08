import { Alert } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { ActionLinkButton } from '../../components/ActionButton'
import { repositoryApi, type LocalArtifactVerificationResult } from '../../services/api'

const resultMessages = {
  matched: { type: 'success', title: '实算摘要与登记摘要一致' },
  mismatch: { type: 'error', title: '本地制品与登记摘要不一致' },
  unregistered: { type: 'warning', title: '暂无可用于比对的登记摘要' },
} as const

const algorithms = [
  { key: 'sha256', label: 'SHA-256' },
  { key: 'md5', label: 'MD5' },
] as const

export default function LocalArtifactVerification({ repositoryId }: { repositoryId: number }) {
  const request = useRef<AbortController | null>(null)
  const [loading, setLoading] = useState(false)
  const [result, setResult] = useState<LocalArtifactVerificationResult | null>(null)
  const [error, setError] = useState('')

  useEffect(() => () => request.current?.abort(), [])

  const verify = async () => {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    setResult(null)
    setError('')
    try {
      const res = await repositoryApi.verifyLocalArtifact(repositoryId, controller.signal)
      if (res.code !== 0 || !res.data) throw new Error('本地制品核验未返回结果')
      if (!controller.signal.aborted) setResult(res.data)
    } catch (failure: any) {
      if (!controller.signal.aborted) {
        const detail = failure?.response?.data?.detail
        setError(typeof detail === 'string' ? detail : '本地制品核验失败，请重试')
      }
    } finally {
      request.current = null
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  return (
    <div style={{ marginTop: 16 }}>
      <ActionLinkButton loading={loading} onClick={() => void verify()}>
        核验本地制品
      </ActionLinkButton>
      {error && <Alert type="error" message={error} showIcon style={{ marginTop: 8 }} />}
      {result && (
        <Alert
          type={resultMessages[result.status].type}
          message={resultMessages[result.status].title}
          showIcon
          style={{ marginTop: 8 }}
          description={(
            <div style={{ overflowWrap: 'anywhere' }}>
              <p>版本 {result.version || '未登记'}，已读取 {result.bytes.toLocaleString('zh-CN')} 字节</p>
              {algorithms.map(({ key, label }) => (
                <div key={key} style={{ marginBottom: 8 }}>
                  <div>{label} 实算值 <code>{result.actual[key]}</code></div>
                  {result.registered[key] && (
                    <div>{label} 登记值 <code>{result.registered[key]}</code>（{result.matches[key] ? '一致' : '不一致'}）</div>
                  )}
                </div>
              ))}
            </div>
          )}
        />
      )}
    </div>
  )
}
