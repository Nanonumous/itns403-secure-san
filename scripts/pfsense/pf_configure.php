<?php
/*
 * ITNS403 pfSense configuration (idempotent). Run on pfSense:  php /tmp/pf_configure.php
 *  - LAN  em2 10.10.30.1/24 (VMnet4, security testing net), DHCP off, no anti-lockout (GUI not exposed to Kali)
 *  - OPT1 em1 10.10.10.1/24 "SAN_A" (VMnet2)   OPT2 em3 10.10.20.1/24 "SAN_B" (VMnet3)
 *  - LAN rules: ICMP echo to storage SAN IPs (routing proof, logged); iSCSI "auth-test window" (DISABLED by default);
 *    explicit block+log everything else. SAN_A/SAN_B: block+log (SAN hosts may not initiate through the firewall).
 *  - Remote syslog (firewall + auth events) to SAN client 192.168.89.138:514 over the management network.
 */
require_once("config.inc");
require_once("interfaces.inc");
require_once("filter.inc");
require_once("shaper.inc");
require_once("services.inc");
require_once("system.inc");
require_once("util.inc");

function itns_if($name, $descr, $nic, $ip) {
    $i = config_get_path("interfaces/{$name}", []);
    $i['descr'] = $descr; $i['if'] = $nic; $i['enable'] = '';
    $i['ipaddr'] = $ip; $i['subnet'] = '24'; $i['spoofmac'] = $i['spoofmac'] ?? '';
    unset($i['blockpriv'], $i['blockbogons'], $i['gateway']);
    config_set_path("interfaces/{$name}", $i);
}

/* Interfaces */
$lan = config_get_path('interfaces/lan', []);
$lan['if'] = 'em2'; $lan['enable'] = ''; $lan['ipaddr'] = '10.10.30.1'; $lan['subnet'] = '24';
unset($lan['ipaddrv6'], $lan['subnetv6'], $lan['track6-interface'], $lan['track6-prefix-id']);
config_set_path('interfaces/lan', $lan);
itns_if('opt1', 'SAN_A', 'em1', '10.10.10.1');
itns_if('opt2', 'SAN_B', 'em3', '10.10.20.1');

/* DHCP off on LAN (v4 and v6), no anti-lockout on LAN */
config_del_path('dhcpd/lan/enable');
config_del_path('dhcpdv6/lan/enable');
config_set_path('system/webgui/noantilockout', '');

/* Firewall rules: keep everything not on lan/opt1/opt2, then add ours */
$keep = [];
foreach (config_get_path('filter/rule', []) as $r) {
    if (!in_array($r['interface'] ?? '', ['lan', 'opt1', 'opt2'])) { $keep[] = $r; }
}
$t = time();
$R = function ($a) use (&$t) { $a['tracker'] = (string)($t++); return $a; };
$new = [
  $R(['type'=>'pass','interface'=>'lan','ipprotocol'=>'inet','protocol'=>'icmp','icmptype'=>'echoreq',
      'source'=>['network'=>'lan'],'destination'=>['address'=>'10.10.10.10'],'log'=>'',
      'descr'=>'ITNS403 ICMP echo Kali net -> storage SAN_A (routing check)']),
  $R(['type'=>'pass','interface'=>'lan','ipprotocol'=>'inet','protocol'=>'icmp','icmptype'=>'echoreq',
      'source'=>['network'=>'lan'],'destination'=>['address'=>'10.10.20.10'],'log'=>'',
      'descr'=>'ITNS403 ICMP echo Kali net -> storage SAN_B (routing check)']),
  $R(['type'=>'pass','interface'=>'lan','ipprotocol'=>'inet','protocol'=>'tcp','disabled'=>'',
      'source'=>['address'=>'10.10.30.100'],'destination'=>['address'=>'10.10.10.10','port'=>'3260'],'log'=>'',
      'descr'=>'ITNS403 AUTH-TEST WINDOW Kali -> iSCSI SAN_A (enable only during T4.4)']),
  $R(['type'=>'block','interface'=>'lan','ipprotocol'=>'inet46','source'=>['network'=>'lan'],
      'destination'=>['any'=>''],'log'=>'','descr'=>'ITNS403 default deny testing net (logged)']),
  $R(['type'=>'block','interface'=>'opt1','ipprotocol'=>'inet46','source'=>['any'=>''],
      'destination'=>['any'=>''],'log'=>'','descr'=>'ITNS403 SAN_A hosts may not initiate via firewall (logged)']),
  $R(['type'=>'block','interface'=>'opt2','ipprotocol'=>'inet46','source'=>['any'=>''],
      'destination'=>['any'=>''],'log'=>'','descr'=>'ITNS403 SAN_B hosts may not initiate via firewall (logged)']),
];
config_set_path('filter/rule', array_merge($keep, $new));

/* Remote syslog to the monitoring host (SAN client) */
$s = config_get_path('syslog', []);
$s['enable'] = ''; $s['remoteserver'] = '192.168.89.138:514'; $s['ipproto'] = 'ipv4';
$s['filter'] = ''; $s['auth'] = ''; $s['sourceip'] = '';
config_set_path('syslog', $s);

write_config("ITNS403: interfaces LAN/SAN_A/SAN_B, DHCP off, rules, remote syslog");

foreach (['lan', 'opt1', 'opt2'] as $ifn) { interface_configure($ifn, true); }
services_dhcpd_configure();
system_syslogd_start();
filter_configure_sync();
echo "ITNS403 PF CONFIG DONE\n";
