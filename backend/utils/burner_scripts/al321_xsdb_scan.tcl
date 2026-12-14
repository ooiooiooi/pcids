proc pcids_value {item key} {
  if {[dict exists $item $key]} {
    return [dict get $item $key]
  }
  return ""
}

proc pcids_escape {value} {
  return [string map [list "\\" "\\\\" "|" "/" "\r" " " "\n" " "] $value]
}

set targetsHelp [help targets]
puts "__PCIDS_HELP_TARGETS_BEGIN__"
puts $targetsHelp
puts "__PCIDS_HELP_TARGETS_END__"
if {[string first "-target-properties" $targetsHelp] < 0} {
  puts stderr "Installed xsdb does not support targets -target-properties."
  exit 2
}

set connectHelp [help connect]
puts "__PCIDS_HELP_CONNECT_BEGIN__"
puts $connectHelp
puts "__PCIDS_HELP_CONNECT_END__"

connect -url $::env(PCIDS_AL321_FLASH_URL)
set targetList [targets -target-properties]
foreach item $targetList {
  puts "__PCIDS_TARGET__serial=[pcids_escape [pcids_value $item jtag_cable_serial]]|cable_name=[pcids_escape [pcids_value $item jtag_cable_name]]|target_name=[pcids_escape [pcids_value $item name]]|device_name=[pcids_escape [pcids_value $item jtag_device_name]]|target_ctx=[pcids_escape [pcids_value $item target_ctx]]|target_id=[pcids_escape [pcids_value $item target_id]]"
}
disconnect
exit 0
