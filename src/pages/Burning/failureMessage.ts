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

    const swdMemoryFault = /\bMemory transfer fault \(SWD\/JTAG communication failure \(FAULT ACK\)\)\s*@\s*(0x[\da-f]+(?:-0x[\da-f]+)?)(?:\s+\[__main__\])?/i
    if (swdMemoryFault.test(part)) {
      return part.replace(swdMemoryFault, (_match, address: string) =>
        `烧录器访问目标芯片内存失败（${address}）。请先核对所选产品、板上芯片和固件型号，再检查 SWD/JTAG 接线及目标板供电。`,
      )
    }

    const oldReadbackMismatch = /(?:\[WRITE_VERIFY\]\s+)?\bFAIL:\s*Readback data mismatch at (0x[\da-f]+)\s*$/i
    if (oldReadbackMismatch.test(part)) {
      return part.replace(oldReadbackMismatch, (_match, address: string) =>
        `写入后校验失败。Flash 地址 ${address.toUpperCase().replace('0X', '0x')} 的读回内容与固件不一致。`,
      )
    }

    return part.replace(/\bUnsupported pyOCD target:\s*(\S.*)$/i, (_match, target: string) =>
      `pyOCD 不支持目标芯片型号「${target.trim()}」。请核对板卡的实际芯片型号和所选烧录工具。`,
    )
  }).join('')
}
