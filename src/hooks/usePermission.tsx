/**
 * 权限管理 Hook
 */
import { useCallback, useSyncExternalStore } from 'react'
import { permissionState } from '../services/permissionState'

const usePermissionStore = Object.assign(
  () => useSyncExternalStore(permissionState.subscribe, permissionState.getState, permissionState.getState),
  permissionState,
)

// 权限 Hook
export const usePermission = () => {
  const store = usePermissionStore()

  const checkPermission = useCallback(
    (code: string): boolean => {
      return store.hasPermission(code)
    },
    [store]
  )

  const checkMenu = useCallback(
    (path: string): boolean => {
      return store.hasMenu(path)
    },
    [store]
  )

  return {
    permissions: store.permissions,
    menus: store.menus,
    hasPermission: checkPermission,
    hasMenu: checkMenu,
    setPermissions: store.setPermissions,
    setMenus: store.setMenus,
    setAccess: store.setAccess,
    clearPermissions: store.clear,
  }
}

// 权限组件 props
export interface PermissionProps {
  code: string
  children: React.ReactNode
  fallback?: React.ReactNode
}

// 权限组件
export const Permission: React.FC<PermissionProps> = ({
  code,
  children,
  fallback = null,
}) => {
  const { hasPermission } = usePermission()

  if (hasPermission(code)) {
    return <>{children}</>
  }

  return <>{fallback}</>
}

// 菜单过滤 Hook
export const useFilterMenus = () => {
  const { hasPermission } = usePermission()

  const filterMenus = useCallback(
    (menus: any[]) => {
      const filter = (menuList: any[]): any[] => {
        return menuList
          .filter((menu) => {
            const pathKey = menu.path?.replace(/^\//, '') || ''
            return hasPermission(`${pathKey}:view`)
          })
          .map((menu) => ({
            ...menu,
            children: menu.children ? filter(menu.children) : [],
          }))
          .filter((menu) => !menu.children || menu.children.length > 0)
      }
      return filter(menus)
    },
    [hasPermission]
  )

  return filterMenus
}

export default usePermissionStore
