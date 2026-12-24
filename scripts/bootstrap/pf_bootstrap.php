<?php
/* ITNS403 pfSense bootstrap: enable key-only SSH for admin and allow
 * management (SSH 22 / HTTPS 443) on WAN from the Windows host 192.168.89.1 only.
 * Run on pfSense console (option 8 shell):  php /tmp/pfb.php            */
require_once("config.inc");
require_once("auth.inc");
require_once("filter.inc");
require_once("shaper.inc");
require_once("util.inc");
$pub  = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHdvFckD/FK/PylzK7GBJJdbtD0f5nVL3D+KyecQ0tnj itns403-project-automation";
$mgmt = "192.168.89.1";
config_set_path('system/ssh/enable', 'enabled');
config_set_path('system/ssh/sshdkeyonly', 'enabled');
$users = config_get_path('system/user', []);
foreach ($users as $i => $u) {
    if ($u['name'] === 'admin') { $users[$i]['authorizedkeys'] = base64_encode($pub); $admin_idx = $i; }
}
config_set_path('system/user', $users);
config_del_path('interfaces/wan/blockpriv');   /* VMware NAT management net is RFC1918 */
$rules = config_get_path('filter/rule', []);
$have = [];
foreach ($rules as $r) { $have[$r['descr'] ?? ''] = true; }
$t = time();
foreach (['22' => 'SSH', '443' => 'HTTPS'] as $port => $name) {
    $d = "ITNS403 mgmt $name from Windows host";
    if (isset($have[$d])) continue;
    array_unshift($rules, [
        'type' => 'pass', 'interface' => 'wan', 'ipprotocol' => 'inet', 'protocol' => 'tcp',
        'source' => ['address' => $mgmt],
        'destination' => ['network' => 'wanip', 'port' => $port],
        'descr' => $d, 'tracker' => (string)($t++),
    ]);
}
config_set_path('filter/rule', $rules);
write_config("ITNS403 bootstrap: key-only SSH + WAN mgmt from 192.168.89.1");
local_user_set(config_get_path("system/user/{$admin_idx}"));
filter_configure_sync();
send_event("service restart sshd");
echo "ITNS403 BOOTSTRAP DONE\n";
