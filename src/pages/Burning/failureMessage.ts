export function localizeBurningFailure(reason: string): string {
  // Task history can store several tool errors joined by the backend with a Chinese semicolon.
  return reason.split(/(；|\r?\n)/).map((part) => {
    const hdscTarget = /\bV6\.04 could not uniquely match target '(.+?)'\s*;\s*candidates:\s*(.*)$/i
    if (hdscTarget.test(part)) {
      return part.replace(hdscTarget, (_match, target: string, candidates: string) => {
        const models = candidates.trim()
        return models
          ? `目标芯片型号「${target}」匹配到多个候选型号：${models}。请填写实际芯片的完整型号。`
          : `找不到目标芯片型号「${target}」。请核对板卡的实际芯片型号，并在烧录配置中填写完整型号。`
      })
    }

    const hdscProfile = /\bprofile target (['"])(.+?)\1 does not match requested target (['"])(.+?)\3/i
    if (hdscProfile.test(part)) {
      return part.replace(hdscProfile, (_match, _profileQuote, profile: string, _targetQuote, target: string) =>
        `烧录配置支持的芯片型号「${profile}」与任务设置的「${target}」不一致。请核对板卡型号和烧录配置。`,
      )
    }

    return part.replace(/\bUnsupported pyOCD target:\s*(\S.*)$/i, (_match, target: string) =>
      `pyOCD 不支持目标芯片型号「${target.trim()}」。请核对板卡的实际芯片型号和所选烧录工具。`,
    )
  }).join('')
}
