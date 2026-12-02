import { createRoot } from 'react-dom/client'
import { App, ConfigProvider } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import Burning from '../../src/pages/Burning'
import Burner from '../../src/pages/Burner'
import permissions from '../../src/hooks/usePermission'
import '../../src/styles/index.css'

permissions.getState().setPermissions(['all'])
localStorage.setItem('pcids.repository.currentProject', JSON.stringify({ projectKey: 'proj_test', projectName: '回归项目' }))
createRoot(document.getElementById('root')!).render(
  <ConfigProvider><App><MemoryRouter>{location.search.includes('device') ? <Burner /> : <Burning />}</MemoryRouter></App></ConfigProvider>,
)
