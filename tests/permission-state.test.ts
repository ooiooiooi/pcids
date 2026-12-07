import assert from 'node:assert/strict'
import test from 'node:test'
import { createPermissionState } from '../src/services/permissionState'

test('permission state denies by default and grants only exact codes or administrator access', () => {
  const state = createPermissionState()
  assert.equal(state.getState().hasPermission('task:create'), false)
  state.getState().setPermissions(['task:view'])
  assert.equal(state.getState().hasPermission('task:view'), true)
  assert.equal(state.getState().hasPermission('task:create'), false)
  state.getState().setPermissions(['all'])
  assert.equal(state.getState().hasPermission('task:create'), true)
  state.getState().clear()
  assert.equal(state.getState().hasPermission('task:view'), false)
})

test('nested menus remain accessible and logout clears both permissions and menus', () => {
  const state = createPermissionState()
  const cyclic: any = { path: '/loop', children: [] }
  cyclic.children.push(cyclic)
  state.getState().setMenus([{ path: '/', children: [{ path: '/task' }] }, cyclic])
  state.getState().setPermissions(['task:view'])
  assert.equal(state.getState().hasMenu('/task'), true)
  assert.equal(state.getState().hasMenu('/missing'), false)
  state.getState().clear()
  assert.equal(state.getState().hasMenu('/task'), false)
  assert.deepEqual(state.getState().menus, [])
})

test('subscribers see stable snapshots and can unsubscribe', () => {
  const state = createPermissionState()
  const original = state.getState()
  const received: string[][] = []
  const unsubscribe = state.subscribe(() => received.push(state.getState().permissions))
  assert.equal(state.getState(), original)
  const permissions = ['task:view']
  state.getState().setPermissions(permissions)
  permissions.push('all')
  assert.equal(state.getState().hasPermission('all'), false)
  assert.notEqual(state.getState(), original)
  assert.equal(state.getState().setPermissions, original.setPermissions)
  assert.deepEqual(original.permissions, [])
  state.getState().clear()
  unsubscribe()
  state.getState().setPermissions(['all'])
  assert.deepEqual(received, [['task:view'], []])
  assert.equal(createPermissionState().getState().hasPermission('task:view'), false)
})

test('a new session publishes permissions and menus together to mounted subscribers', () => {
  const state = createPermissionState()
  const seen: Array<[boolean, boolean]> = []
  state.subscribe(() => {
    const { hasPermission, hasMenu } = state.getState()
    seen.push([hasPermission('burning:view'), hasMenu('/burning')])
  })
  state.getState().setAccess(['burning:view'], [{ path: '/burning' }])
  state.getState().setAccess([], [])
  assert.deepEqual(seen, [[true, true], [false, false]])
})
