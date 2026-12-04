import React, { lazy } from 'react'
import ReactDOM from 'react-dom/client'
import { HashRouter, Routes, Route, Navigate, useOutletContext } from 'react-router-dom'
import { ConfigProvider, App as AntdApp, message } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import App from './App'
import Login from './pages/Login'
import BackendServiceErrorNotice from './components/BackendServiceErrorNotice'
import LicenseGate from './components/LicenseGate'
import { installGlobalBackendFetchGuard, installGlobalBackendMessageGuard } from './services/backendErrorCenter'
import './styles/index.css'

const Workbench = lazy(() => import('./pages/Workbench'))
const Repository = lazy(() => import('./pages/Repository'))
const Burning = lazy(() => import('./pages/Burning'))
const Injection = lazy(() => import('./pages/Injection'))
const Protocol = lazy(() => import('./pages/Protocol'))
const Record = lazy(() => import('./pages/Record'))
const Product = lazy(() => import('./pages/Product'))
const Burner = lazy(() => import('./pages/Burner'))
const Script = lazy(() => import('./pages/Script'))
const LoginLog = lazy(() => import('./pages/LoginLog'))
const OperationLog = lazy(() => import('./pages/OperationLog'))
const User = lazy(() => import('./pages/User'))
const Role = lazy(() => import('./pages/Role'))

// 配置 Ant Design 主题
const theme = {
  token: {
    colorPrimary: '#4361ee',
    colorSuccess: '#3DD07B',
    colorWarning: '#F5C400',
    colorError: '#F53F3F',
    borderRadius: 6,
    fontFamily: "'PingFang SC', 'AlibabaPuHuiTi', 'Microsoft YaHei', sans-serif",
  },
  components: {
    Button: {
      borderRadius: 6,
      controlHeight: 38,
    },
    Input: {
      borderRadius: 10,
      controlHeight: 32,
    },
    Select: {
      borderRadius: 10,
      controlHeight: 32,
    },
    DatePicker: {
      borderRadius: 10,
      controlHeight: 32,
    },
    Card: {
      borderRadiusLG: 6,
    },
  },
}

const WorkbenchWrapper = () => {
  const { openMessage } = useOutletContext<{ openMessage: () => void }>()
  return <Workbench onOpenMessage={openMessage} />
}

installGlobalBackendFetchGuard()
installGlobalBackendMessageGuard(message)

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ConfigProvider locale={zhCN} theme={theme}>
      <AntdApp style={{ height: '100%' }}>
        <BackendServiceErrorNotice />
        <LicenseGate>
          <HashRouter>
            <Routes>
              <Route path="/login" element={<Login />} />
              <Route path="/" element={<App />}>
                <Route index element={<Navigate to="/workbench" replace />} />
                <Route path="workbench" element={<WorkbenchWrapper />} />
                <Route path="repository" element={<Repository />} />
                <Route path="burning" element={<Burning />} />
                <Route path="injection" element={<Injection />} />
                <Route path="protocol" element={<Protocol />} />
                <Route path="record" element={<Record />} />
                <Route path="product" element={<Product />} />
                <Route path="burner" element={<Burner />} />
                <Route path="script" element={<Script />} />
                <Route path="log/login" element={<LoginLog />} />
                <Route path="log/operation" element={<OperationLog />} />
                <Route path="user" element={<User />} />
                <Route path="role" element={<Role />} />
              </Route>
            </Routes>
          </HashRouter>
        </LicenseGate>
      </AntdApp>
    </ConfigProvider>
  </React.StrictMode>,
)
