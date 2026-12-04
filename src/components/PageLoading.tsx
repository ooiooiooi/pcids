import { Spin } from 'antd'

export default function PageLoading({ label = '正在加载页面…' }: { label?: string }) {
  return (
    <div className="pcids-page-loading" role="status">
      <Spin size="small" />
      <span>{label}</span>
    </div>
  )
}
