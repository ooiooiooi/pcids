/** Repository details use a direct object; tolerate the standard envelope too. */
export function repositoryFromSubmitResponse(response: any, expectedId: number) {
  if (response?.code !== undefined && response.code !== 0) throw new Error('制品查询失败')
  const repository = response?.code === 0 ? response.data : response
  if (!repository || Number(repository.id) !== expectedId) throw new Error('制品查询结果不匹配')
  return repository
}
