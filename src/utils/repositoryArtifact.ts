type ArtifactCreatorMetadata = {
  created_user_name?: unknown
  createdBy?: unknown
}

type RepositoryCreatorMetadata = {
  created_user_name?: unknown
  createdUserName?: unknown
}

export function getArtifactCreatorName(
  fileDetail?: ArtifactCreatorMetadata | null,
  repoDetail?: RepositoryCreatorMetadata | null,
  firstLeafDetail?: ArtifactCreatorMetadata | null,
) {
  const candidates = [
    fileDetail?.created_user_name,
    fileDetail?.createdBy,
    firstLeafDetail?.created_user_name,
    firstLeafDetail?.createdBy,
    repoDetail?.created_user_name,
    repoDetail?.createdUserName,
  ]
  return candidates.map((name) => String(name ?? '').trim()).find(Boolean) || '-'
}
