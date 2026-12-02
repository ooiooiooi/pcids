import assert from 'node:assert/strict'
import test from 'node:test'
import { repositoryFromSubmitResponse } from '../src/pages/Burning/submission'

test('submit accepts the real direct repository response and the standard envelope', () => {
  const repo = { id: 7, name: 'firmware.bin', local_exists: true }
  assert.equal(repositoryFromSubmitResponse(repo, 7), repo)
  assert.equal(repositoryFromSubmitResponse({ code: 0, data: repo }, 7), repo)
})
test('submit rejects errors, missing details and a different repository', () => {
  for (const response of [null, {}, { code: 0 }, { id: 8 }, { code: 403, data: { id: 7 } }]) {
    assert.throws(() => repositoryFromSubmitResponse(response, 7))
  }
})
