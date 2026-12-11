proc pcids_value {item key} {
  if {[dict exists $item $key]} {
    return [dict get $item $key]
  }
  return ""
}

set expectedSerial $::env(BURNER_SN)
set firmwarePath $::env(FIRMWARE_PATH)
set configuredTarget ""
if {[info exists ::env(TARGET_CHIP)]} {
  set configuredTarget $::env(TARGET_CHIP)
}
if {$expectedSerial eq ""} {
  puts stderr "BURNER_SN is required for AL321 AMD SRAM download."
  exit 2
}
if {![file isfile $firmwarePath]} {
  puts stderr "AL321 bitstream does not exist: $firmwarePath"
  exit 2
}

connect -url TCP:127.0.0.1:3121
set detectedFpgaTargets {}
set detectedFpgaName "unknown"
set detectedFpgaIdcode "unknown"
set detectedFpgaContext ""
foreach item [jtag targets -target-properties] {
  if {[pcids_value $item jtag_cable_serial] eq $expectedSerial &&
      [pcids_value $item is_fpga] eq "1"} {
    lappend detectedFpgaTargets $item
  }
}
if {[llength $detectedFpgaTargets] != 1} {
  puts stderr "Expected exactly one physical FPGA on AL321 serial $expectedSerial; found [llength $detectedFpgaTargets]."
  disconnect
  exit 2
}
set detectedFpga [lindex $detectedFpgaTargets 0]
set detectedFpgaName [pcids_value $detectedFpga name]
set detectedFpgaIdcode [pcids_value $detectedFpga idcode]
set detectedFpgaContext [pcids_value $detectedFpga jtag_device_ctx]

set matchedTargets {}
foreach item [targets -target-properties] {
  set serial [pcids_value $item jtag_cable_serial]
  set targetName [string tolower [pcids_value $item name]]
  set targetId [pcids_value $item target_id]
  set targetIsFpga [pcids_value $item is_fpga]
  set targetDeviceContext [pcids_value $item jtag_device_ctx]
  # AMD tool versions expose programmable targets differently.  A
  # discrete FPGA can carry is_fpga=1 directly, while Zynq devices
  # expose the programmable fabric as PL.  Select by the exact bound
  # cable and the live FPGA context, never by a model-name allowlist.
  set contextMatches [expr {$detectedFpgaContext eq "" ||
      $targetDeviceContext eq "" ||
      $targetDeviceContext eq $detectedFpgaContext}]
  if {$serial eq $expectedSerial && $targetId ne "" &&
      $contextMatches &&
      ($targetIsFpga eq "1" || $targetName eq "pl")} {
    lappend matchedTargets $item
  }
}

if {[llength $matchedTargets] != 1} {
  puts stderr "Expected exactly one programmable FPGA target on AL321 serial $expectedSerial; found [llength $matchedTargets]."
  disconnect
  exit 2
}

set selected [lindex $matchedTargets 0]
set selectedId [pcids_value $selected target_id]
set deviceContext [pcids_value $selected jtag_device_ctx]
set bitstreamPart "unknown"
set bitstreamFile [open $firmwarePath rb]
fconfigure $bitstreamFile -translation binary
set bitstreamHeader [read $bitstreamFile 512]
close $bitstreamFile
regexp -nocase {(xc[a-z0-9]+-[a-z0-9-]+)} $bitstreamHeader _ bitstreamPart
puts "__PCIDS_AL321_SRAM_TARGET__serial=$expectedSerial|target_id=$selectedId|target_name=[pcids_value $selected name]|device_ctx=$deviceContext|detected_fpga=$detectedFpgaName|idcode=$detectedFpgaIdcode|configured_target=$configuredTarget|bitstream_part=$bitstreamPart"
targets $selectedId
puts "Programming AL321 SRAM through AMD xsdb using the exact bound cable serial."
if {[catch {fpga -file $firmwarePath} programmingError]} {
  puts stderr "__PCIDS_AL321_ERROR__:AL321 bitstream is incompatible with the physical FPGA: file target $bitstreamPart; JTAG detected $detectedFpgaName (IDCODE=$detectedFpgaIdcode). Programming stopped before writing. Use a .bit file built for $detectedFpgaName."
  puts stderr "AL321 SRAM programming was safely refused: $programmingError"
  puts stderr "Bound cable serial: $expectedSerial"
  puts stderr "Detected FPGA JTAG context: $deviceContext"
  puts stderr "Bitstream target part: $bitstreamPart"
  if {$configuredTarget ne ""} {
    puts stderr "Configured target chip: $configuredTarget"
  }
  puts stderr "Use a bitstream built for the physically connected FPGA. Compatibility checks will not be bypassed."
  disconnect
  exit 3
}
disconnect
exit 0
