import { createRoot } from 'react-dom/client'
import { App, ConfigProvider } from 'antd'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import Burning from '../../src/pages/Burning'
import Burner from '../../src/pages/Burner'
import Repository from '../../src/pages/Repository'
import permissions from '../../src/hooks/usePermission'
import '../../src/styles/index.css'

permissions.getState().setPermissions(['all'])
localStorage.setItem('pcids.repository.currentProject', JSON.stringify({ projectKey: 'proj_test', projectName: '回归项目' }))
const testInstallJump = location.search.includes('install-jump')
const page = testInstallJump ? (
  <Routes>
    <Route path="/repository" element={<Repository />} />
    <Route path="/burning" element={<Burning />} />
  </Routes>
) : location.search.includes('device') ? <Burner />
  : location.search.includes('repository') ? <Repository />
  : <Burning />
createRoot(document.getElementById('root')!).render(
  <ConfigProvider><App><MemoryRouter initialEntries={testInstallJump ? ['/repository'] : ['/']}>{page}</MemoryRouter></App></ConfigProvider>,
)
