
<?php
error_reporting(E_ALL);

require_once __DIR__ . '/config.php';

$data = json_decode(file_get_contents('php://input'));

if (!$data) {
    http_response_code(400);
    exit;
}

if ($data->type === 'confirmation') {
    if (isset($data->group_id) && $data->group_id == 244615931) {
        echo $config->confirm_token;
    }
    exit;
}

if (!isset($data->secret) || $config->secret !== $data->secret) {
    http_response_code(403);
    exit;
}

if ($data->type === 'message_new') {
    echo 'ok';

    require_once __DIR__ . '/controllers/Routes.php';

    $routes = new Routes($data);
    $routes->route();
}
