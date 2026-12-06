import { createRoot } from 'react-dom/client'
import { Permission, usePermission } from '../../src/hooks/usePermission'

function Controls() {
  const { setPermissions, setMenus, clearPermissions } = usePermission()
  return <>
    <button onClick={() => { setPermissions(['task:create']); setMenus([{ path: '/tasks' }]) }}>授予权限</button>
    <button onClick={clearPermissions}>退出登录</button>
  </>
}
function Status() {
  const { hasMenu } = usePermission()
  return <>
    <Permission code="task:create" fallback={<span>禁止创建</span>}><button>创建任务</button></Permission>
    <span>{hasMenu('/tasks') ? '任务菜单可见' : '任务菜单隐藏'}</span>
  </>
}
createRoot(document.getElementById('root')!).render(<><Controls /><Status /></>)
