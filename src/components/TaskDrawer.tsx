import { Drawer } from 'antd'
import type { DrawerProps } from 'antd'

export default function TaskDrawer({ width = 392, ...props }: DrawerProps) {
  return (
    <Drawer
      placement="right"
      width={width}
      rootStyle={{ top: 'var(--pcids-app-header-height)' }}
      styles={{
        header: { padding: '18px 20px 0', borderBottom: 'none' },
        body: { padding: '0 20px 20px' },
      }}
      {...props}
    />
  )
}
