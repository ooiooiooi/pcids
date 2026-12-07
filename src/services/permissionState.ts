/** Application-owned permission state. Server-side authorization remains authoritative. */
export interface PermissionSnapshot {
  permissions: string[]
  menus: any[]
  setPermissions: (permissions: string[]) => void
  setMenus: (menus: any[]) => void
  setAccess: (permissions: string[], menus: any[]) => void
  hasPermission: (code: string) => boolean
  hasMenu: (path: string) => boolean
  clear: () => void
}

export function createPermissionState() {
  const listeners = new Set<() => void>()
  const update = (patch: Partial<Pick<PermissionSnapshot, 'permissions' | 'menus'>>) => {
    snapshot = { ...snapshot, ...patch }
    for (const listener of [...listeners]) listener()
  }
  let snapshot: PermissionSnapshot = {
    permissions: [],
    menus: [],
    setPermissions: permissions => update({ permissions: [...permissions] }),
    setMenus: menus => update({ menus: [...menus] }),
    setAccess: (permissions, menus) => update({ permissions: [...permissions], menus: [...menus] }),
    hasPermission: code => snapshot.permissions.includes('all') || snapshot.permissions.includes(code),
    hasMenu: path => {
      const pending = [...snapshot.menus]
      const visited = new Set<any>()
      while (pending.length) {
        const menu = pending.pop()
        if (!menu || visited.has(menu)) continue
        visited.add(menu)
        if (menu.path === path) return true
        if (Array.isArray(menu.children)) pending.push(...menu.children)
      }
      return false
    },
    clear: () => update({ permissions: [], menus: [] }),
  }
  return {
    getState: () => snapshot,
    subscribe: (listener: () => void) => {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
  }
}

export const permissionState = createPermissionState()
