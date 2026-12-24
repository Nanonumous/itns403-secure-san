<?php
/* ITNS403: open/close the logged "AUTH-TEST WINDOW" rule (Kali -> 10.10.10.10:3260). Usage: php pf_authwindow.php open|close */
require_once("config.inc"); require_once("filter.inc"); require_once("shaper.inc");
$open = ($argv[1] ?? '') === 'open';
$rules = config_get_path('filter/rule', []);
foreach ($rules as $i => $r) {
    if (strpos($r['descr'] ?? '', 'AUTH-TEST WINDOW') !== false) {
        if ($open) unset($rules[$i]['disabled']); else $rules[$i]['disabled'] = '';
    }
}
config_set_path('filter/rule', $rules);
write_config("ITNS403 auth-test window " . ($open ? "OPEN" : "CLOSED"));
echo "window " . ($open ? "OPEN" : "CLOSED") . "\n";
