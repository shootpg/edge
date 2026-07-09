'use strict';
'require view';
'require fs';
'require ui';
'require poll';
'require rpc';
'require network';

var callSystemBoard = rpc.declare({
	object: 'system',
	method: 'board'
});

var callSystemInfo = rpc.declare({
	object: 'system',
	method: 'info'
});

var callNetworkInterfaceDump = rpc.declare({
	object: 'network.interface',
	method: 'dump',
	expect: { 'interface': [] }
});

var callNetworkDeviceStatus = rpc.declare({
	object: 'network.device',
	method: 'status',
	params: [ 'name' ],
	expect: { '': {} }
});

var callDHCPLeases = rpc.declare({
	object: 'luci-rpc',
	method: 'getDHCPLeases',
	expect: { '': {} }
});

var callHostHints = rpc.declare({
	object: 'luci-rpc',
	method: 'getHostHints',
	expect: { '': {} }
});

var callWifiAssoc = rpc.declare({
	object: 'iwinfo',
	method: 'assoclist',
	params: [ 'device' ],
	expect: { results: [] }
});

function fmtTime(ts) {
	if (!ts)
		return '-';

	return new Date(ts * 1000).toLocaleString();
}

function fmtBytes(value) {
	value = Number(value || 0);

	if (value >= 1073741824)
		return '%.2f GiB'.format(value / 1073741824);
	if (value >= 1048576)
		return '%.2f MiB'.format(value / 1048576);
	if (value >= 1024)
		return '%.2f KiB'.format(value / 1024);

	return '%d B'.format(value);
}

function fmtAge(seconds) {
	if (seconds == null)
		return '-';

	seconds = Math.max(0, Number(seconds));

	if (seconds < 60)
		return '%d 秒'.format(seconds);
	if (seconds < 3600)
		return '%d 分 %d 秒'.format(Math.floor(seconds / 60), Math.floor(seconds % 60));

	return '%d 小时 %d 分'.format(Math.floor(seconds / 3600), Math.floor((seconds % 3600) / 60));
}

function fmtDuration(seconds) {
	if (seconds == null || isNaN(Number(seconds)))
		return '-';

	seconds = Math.max(0, Math.floor(Number(seconds)));

	return '%t'.format(seconds);
}

function cell(value) {
	return E('td', { 'class': 'td' }, value == null || value === '' ? '-' : String(value));
}

function badge(text, danger) {
	return E('span', {
		'class': danger ? 'ifacebadge cbi-tooltip-container alert-message warning' : 'ifacebadge'
	}, String(text));
}

function actionButton(text, disabled, handler) {
	return E('button', {
		'class': 'btn cbi-button-action',
		'disabled': disabled ? 'disabled' : null,
		'click': handler
	}, text);
}

function modeButton(text, active, disabled, handler) {
	return E('button', {
		'class': active ? 'btn cbi-button-positive' : 'btn cbi-button',
		'disabled': disabled || active ? 'disabled' : null,
		'style': 'margin-right: 8px',
		'click': handler
	}, text);
}

function parseJson(text) {
	try {
		return JSON.parse(text || '{}');
	}
	catch (e) {
		return {};
	}
}

function commandName(command) {
	var names = {
		'status': '状态采集',
		'block_ip': '拉黑设备',
		'unblock_ip': '解除拉黑',
		'disconnect_wifi': '断开 WiFi',
		'list_clients': '设备列表',
		'network_audit': '网络审计',
		'device_monitor_status': '离线提醒状态',
		'set_device_monitor': '设置离线提醒',
		'list_device_events': '离线提醒事件',
		'hardware_status': '外拓硬件状态',
		'set_hardware_monitor': '设置外拓硬件',
		'set_hardware_output': '外拓硬件输出',
		'list_hardware_events': '外拓硬件事件'
	};

	return names[command] || command || '-';
}

function commandTarget(item) {
	var req = item.request || {};
	var args = req.args || {};

	return args.ip || '-';
}

function commandMode(item) {
	if (item.mode)
		return item.mode;

	var res = item.response || {};
	var results = res.data && res.data.results || [];

	if (!results.length)
		return '-';

	return results.some(function(result) { return result && result.skipped === false; }) ? '真实执行' : '模拟执行';
}

function blacklistText(item) {
	if (!item)
		return '正常';
	if (item.blocked && item.effective)
		return '已拉黑';
	if (item.blocked)
		return '模拟拉黑';
	return '正常';
}

function firstLine(text, fallback) {
	var lines = String(text || '').split(/\n/).filter(function(line) { return line.trim(); });
	return lines.length ? lines[0].trim() : fallback;
}

function extractEthSummary(text) {
	var speed = '-';
	var duplex = '-';
	var autoneg = '-';
	var link = '-';
	var lines = String(text || '').split(/\n/);

	for (var i = 0; i < lines.length; i++) {
		var line = lines[i].trim();
		if (line.indexOf('Speed:') === 0)
			speed = line.replace('Speed:', '').trim();
		else if (line.indexOf('Duplex:') === 0)
			duplex = line.replace('Duplex:', '').trim();
		else if (line.indexOf('Auto-negotiation:') === 0)
			autoneg = line.replace('Auto-negotiation:', '').trim();
		else if (line.indexOf('Link detected:') === 0)
			link = line.replace('Link detected:', '').trim();
	}

	return '%s / %s / 自协商 %s / 链路 %s'.format(speed, duplex, autoneg, link);
}

function lowerMac(mac) {
	return String(mac || '').toLowerCase();
}

function firstIPv4(iface) {
	var addrs = iface && iface['ipv4-address'] || [];
	return addrs.length ? '%s/%s'.format(addrs[0].address, addrs[0].mask) : '-';
}

function defaultGateway(iface) {
	var routes = iface && iface.route || [];
	for (var i = 0; i < routes.length; i++)
		if (routes[i].target === '0.0.0.0' || routes[i].mask === 0)
			return routes[i].nexthop || '-';

	return '-';
}

function findInterface(interfaces, name) {
	for (var i = 0; i < interfaces.length; i++)
		if (interfaces[i].interface === name)
			return interfaces[i];

	return {};
}

function deviceToInterfaceStats(device) {
	var stats = device && device.statistics || {};

	return {
		rx_bytes: stats.rx_bytes || 0,
		rx_packets: stats.rx_packets || 0,
		tx_bytes: stats.tx_bytes || 0,
		tx_packets: stats.tx_packets || 0
	};
}

function rateText(rate) {
	if (!rate || !rate.rate)
		return '-';

	return '%.1f MBit/s%s'.format(Number(rate.rate) / 1000, rate.mhz ? ' / %dMHz'.format(rate.mhz) : '');
}

function formatCpuMetric(metrics) {
	if (metrics && typeof(metrics.cpu_usage) === 'number')
		return '%.1f%%'.format(metrics.cpu_usage);

	return '-';
}

function clientOnlineAge(mac, connectedTime) {
	if (!mac)
		return { text: '-', source: '' };

	if (Number(connectedTime) > 0)
		return { text: fmtDuration(Number(connectedTime)), source: '驱动上报' };

	return { text: '驱动未上报', source: '' };
}

function buildClients(dhcp, hints, assoc) {
	var byMac = {};
	var leases = dhcp && dhcp.dhcp_leases || [];
	var stations = assoc || [];

	for (var i = 0; i < leases.length; i++) {
		var lease = leases[i] || {};
		var mac = lowerMac(lease.macaddr);

		if (!mac)
			continue;

		byMac[mac] = {
			mac: mac,
			ip: lease.ipaddr || '',
			hostname: lease.hostname || '',
			expires: lease.expires,
			online: false
		};
	}

	for (var j = 0; j < stations.length; j++) {
		var sta = stations[j] || {};
		var staMac = lowerMac(sta.mac);
		var hint = hints && hints[sta.mac] || hints && hints[staMac.toUpperCase()] || hints && hints[staMac] || {};
		var item = byMac[staMac] || { mac: staMac };

		item.ip = item.ip || (hint.ipaddrs && hint.ipaddrs[0]) || '';
		item.hostname = item.hostname || hint.name || '';
		item.online = true;
		item.signal = sta.signal != null ? '%d dBm'.format(sta.signal) : '-';
		item.rx_bitrate = rateText(sta.rx);
		item.tx_bitrate = rateText(sta.tx);
		item.inactive = sta.inactive;
		item.connected_time = sta.connected_time;
		var onlineAge = clientOnlineAge(staMac, sta.connected_time);
		item.online_time = onlineAge.text;
		item.online_time_source = onlineAge.source;
		byMac[staMac] = item;
	}

	return Object.keys(byMac).map(function(mac) {
		return byMac[mac];
	}).sort(function(a, b) {
		return (a.online === b.online ? 0 : a.online ? -1 : 1) ||
			String(a.ip || '').localeCompare(String(b.ip || '')) ||
			String(a.mac || '').localeCompare(String(b.mac || ''));
	});
}

function buildState(data) {
	var edge = data.edge || {};
	var board = data.board || {};
	var sys = data.system || {};
	var ifaces = data.interfaces || [];
	var lan = findInterface(ifaces, 'lan');
	var wan = findInterface(ifaces, 'wan');
	var tempRaw = parseFloat(String(data.temperature || '').trim());
	var tempC = isNaN(tempRaw) ? null : (Math.abs(tempRaw) > 1000 ? tempRaw / 1000 : tempRaw);
	var now = Math.floor(Date.now() / 1000);
	var service = edge.service || {};
	var telemetry = {
		device_id: edge.device_id,
		team_name: edge.team_name,
		timestamp: now,
		written_at: now,
		thermal: tempC == null ? [] : [ { name: 'thermal_zone0', temp_c: tempC } ],
		net_dev: {
			interfaces: {
				'br-lan': deviceToInterfaceStats(data.brLanDevice),
				'eth0': deviceToInterfaceStats(data.ethDevice),
				'phy0-ap0': deviceToInterfaceStats(data.wifiDevice)
			}
		}
	};

	return {
		generated_at: now,
		device_id: edge.device_id || board.model || '2k0300-edge-agent',
		team_name: edge.team_name || 'smart-gateway-team',
		board: board,
		system: sys,
		service: service,
		runtime: edge.runtime || {},
		telemetry: telemetry,
		metrics: {
			cpu_usage_text: formatCpuMetric(data.boardMetrics),
			uptime: sys.uptime,
			load: sys.load
		},
		blacklist: edge.blacklist || {},
		device_monitor: edge.device_monitor || {},
		hardware_monitor: edge.hardware_monitor || {},
		clients: buildClients(data.dhcp, data.hints, data.wifiAssoc),
		recent_commands: edge.recent_commands || [],
		live: {
			lan: lan,
			wan: wan,
			brLanDevice: data.brLanDevice || {},
			ethDevice: data.ethDevice || {},
			wifiDevice: data.wifiDevice || {},
			wifiAssoc: data.wifiAssoc || []
		}
	};
}

function renderControlMode(runtime, ctx) {
	var isDryRun = runtime.dry_run !== false;

	return E('div', {}, [
		badge(isDryRun ? '模拟控制' : '真实控制', !isDryRun),
		E('div', { 'style': 'margin-top: 8px' }, [
			modeButton('模拟模式', isDryRun, ctx.busy, ctx.modeHandler('simulate')),
			modeButton('真实控制模式', !isDryRun, ctx.busy, ctx.modeHandler('real'))
		]),
		E('div', { 'class': 'cbi-value-description' }, isDryRun ?
			'模拟模式只记录和展示拉黑结果，不实际写入防火墙。' :
			'真实控制模式会写入防火墙规则，拉黑设备会立即影响联网。')
	]);
}

function renderHardwareMonitor(state, ctx) {
	var monitor = state.hardware_monitor || {};
	var events = monitor.recent_events || [];
	var enabled = monitor.enabled === true;
	var running = monitor.running === true;
	var controlAllowed = monitor.control_enabled === true && monitor.dry_run === false;
	var tempText = monitor.temp_c == null ? '-' : '%.2f °C'.format(Number(monitor.temp_c));
	var fanThresholdC = Number(monitor.fan_on_temp_milli_c || 35000) / 1000;
	var alarmThresholdC = Number(monitor.alarm_on_temp_milli_c || 35000) / 1000;
	var fanThresholdInput = E('input', {
		'type': 'number',
		'step': '0.5',
		'min': '-55',
		'max': '125',
		'value': '%.1f'.format(fanThresholdC),
		'style': 'width: 7em; margin-right: 8px'
	});
	var alarmThresholdInput = E('input', {
		'type': 'number',
		'step': '0.5',
		'min': '-55',
		'max': '125',
		'value': '%.1f'.format(alarmThresholdC),
		'style': 'width: 7em; margin-right: 8px'
	});
	var rows = events.slice(-8).reverse().map(function(event) {
		return E('tr', { 'class': 'tr' }, [
			cell(fmtTime(event.timestamp)),
			E('td', { 'class': 'td' }, badge(event.type || '-', event.severity === 'warning')),
			cell(event.temp_milli_c == null ? '-' : '%.2f °C'.format(Number(event.temp_milli_c) / 1000)),
			cell('风扇:%s / 报警:%s'.format(event.relay_on || event.fan_on ? '开' : '关', event.alarm_on ? '开' : '关')),
			cell(event.message || '-')
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 5 }, E('em', '暂无硬件事件'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '外拓硬件'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr' }, [cell('监测状态'), E('td', { 'class': 'td' }, [
				badge(enabled ? (running ? '已启用/运行中' : '已启用，等待 Agent 重启') : '未启用', enabled && !running),
				' ',
				enabled ?
					actionButton('关闭监测', ctx.busy, ctx.hardwareMonitorHandler('disable')) :
					actionButton('启用监测', ctx.busy, ctx.hardwareMonitorHandler('enable'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('DS18B20 温度'), E('td', { 'class': 'td' }, badge(tempText, monitor.overheat_active || monitor.sensor_failure_active))]),
			E('tr', { 'class': 'tr' }, [cell('温度来源'), cell((monitor.temp_source || monitor.temp_reader || 'auto') + (monitor.temp_detail && monitor.temp_detail.device ? ' / ' + monitor.temp_detail.device : ''))]),
			E('tr', { 'class': 'tr' }, [cell('风扇'), cell((monitor.relay_on || monitor.fan_on) ? '开' : '关')]),
			E('tr', { 'class': 'tr' }, [cell('报警灯'), cell(monitor.alarm_on ? '开' : '关')]),
			E('tr', { 'class': 'tr' }, [cell('模式'), E('td', { 'class': 'td' }, [
				modeButton('Auto', monitor.mode !== 'manual', ctx.busy, ctx.hardwareMonitorHandler('auto')),
				modeButton('Manual', monitor.mode === 'manual', ctx.busy, ctx.hardwareMonitorHandler('manual'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('风扇阈值'), E('td', { 'class': 'td' }, [
				fanThresholdInput,
				'°C ',
				actionButton('保存风扇阈值', ctx.busy, ctx.hardwareThresholdHandler('fan', fanThresholdInput)),
				E('div', { 'class': 'cbi-value-description' }, '高于该值打开 J2-5 风扇继电器，低于该值关闭。')
			])]),
			E('tr', { 'class': 'tr' }, [cell('报警灯阈值'), E('td', { 'class': 'td' }, [
				alarmThresholdInput,
				'°C ',
				actionButton('保存报警阈值', ctx.busy, ctx.hardwareThresholdHandler('alarm', alarmThresholdInput)),
				E('div', { 'class': 'cbi-value-description' }, '高于该值打开 J2-7 报警灯继电器，低于该值关闭。')
			])]),
			E('tr', { 'class': 'tr' }, [cell('GPIO'), cell('DS18B20=%s / 风扇(J2-5)=%s / 报警灯(J2-7)=%s'.format(monitor.ds18b20_gpio || '-', monitor.relay_gpio || '-', monitor.alarm_gpio || '-'))]),
			E('tr', { 'class': 'tr' }, [cell('读取方式'), cell('%s（内核路径：%s）'.format(monitor.temp_reader || 'auto', monitor.kernel_w1_glob || '-'))]),
			E('tr', { 'class': 'tr' }, [cell('Helper'), E('td', { 'class': 'td' }, badge(monitor.helper_exists ? '存在' : '缺失', !monitor.helper_exists))]),
			E('tr', { 'class': 'tr' }, [cell('控制许可'), E('td', { 'class': 'td' }, [
				badge(controlAllowed ? '允许真实 GPIO 控制' : '未允许真实 GPIO 控制', !controlAllowed),
				' ',
				monitor.control_enabled ?
					actionButton('关闭真实控制', ctx.busy, ctx.hardwareMonitorHandler('control_off')) :
					actionButton('允许真实控制', ctx.busy, ctx.hardwareMonitorHandler('control_on'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('手动风扇'), E('td', { 'class': 'td' }, [
				actionButton('打开', ctx.busy || !controlAllowed, ctx.hardwareOutputHandler(true, 'fan')),
				' ',
				actionButton('关闭', ctx.busy || !controlAllowed, ctx.hardwareOutputHandler(false, 'fan'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('手动报警灯'), E('td', { 'class': 'td' }, [
				actionButton('打开', ctx.busy || !controlAllowed, ctx.hardwareOutputHandler(true, 'alarm')),
				' ',
				actionButton('关闭', ctx.busy || !controlAllowed, ctx.hardwareOutputHandler(false, 'alarm'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('最近错误'), cell(monitor.last_error || '-')])
		]),
		E('h4', '最近硬件事件'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '时间'),
				E('th', { 'class': 'th' }, '类型'),
				E('th', { 'class': 'th' }, '温度'),
				E('th', { 'class': 'th' }, '继电器'),
				E('th', { 'class': 'th' }, '说明')
			])
		].concat(rows))
	]);
}

function renderDeviceMonitor(state, ctx) {
	var monitor = state.device_monitor || {};
	var events = monitor.recent_events || [];
	var devices = monitor.devices || [];
	var enabled = monitor.enabled === true;
	var running = monitor.running === true;
	var offlineCount = devices.filter(function(item) { return item && item.online === false && item.alert_emitted; }).length;
	var pendingCount = devices.filter(function(item) { return item && item.pending_alert; }).length;
	var rows = events.slice(-8).reverse().map(function(event) {
		var device = event.device || {};
		var isOnline = event.type === 'device_online';
		var duration = isOnline ? event.offline_duration_sec : event.online_duration_sec;
		return E('tr', { 'class': 'tr' }, [
			cell(fmtTime(event.timestamp)),
			E('td', { 'class': 'td' }, badge(isOnline ? '上线' : '离线', !isOnline)),
			cell(device.hostname || '-'),
			cell(device.ip || '-'),
			cell(device.mac || '-'),
			cell(fmtAge(duration))
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 6 }, E('em', '暂无上下线提醒'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '设备上下线提醒'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr' }, [cell('状态'), E('td', { 'class': 'td' }, [
				badge(enabled ? (running ? '已启用' : '已启用，等待 Agent 重启') : '未启用', enabled && !running),
				' ',
				enabled ?
					actionButton('关闭提醒', ctx.busy, ctx.monitorHandler('disable')) :
					actionButton('启用提醒', ctx.busy, ctx.monitorHandler('enable'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('宽限时间'), E('td', { 'class': 'td' }, [
				'%s 秒'.format(Number(monitor.grace_sec || 0)),
				' ',
				actionButton('60 秒', ctx.busy, ctx.monitorHandler('grace_sec', '60')),
				' ',
				actionButton('180 秒', ctx.busy, ctx.monitorHandler('grace_sec', '180'))
			])]),
			E('tr', { 'class': 'tr' }, [cell('轮询间隔'), cell('%s 秒'.format(Number(monitor.poll_interval_sec || 0)))]),
			E('tr', { 'class': 'tr' }, [cell('监测范围'), cell(monitor.watch_all === false ? '仅 watched_macs' : '全部接入设备')]),
			E('tr', { 'class': 'tr' }, [cell('待确认/已提醒'), cell('%d / %d'.format(pendingCount, offlineCount))])
		]),
		E('h4', '最近上下线提醒'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '提醒时间'),
				E('th', { 'class': 'th' }, '类型'),
				E('th', { 'class': 'th' }, '主机名'),
				E('th', { 'class': 'th' }, 'IP 地址'),
				E('th', { 'class': 'th' }, 'MAC 地址'),
				E('th', { 'class': 'th' }, '时长')
			])
		].concat(rows))
	]);
}

function renderSummary(state, ctx) {
	var telemetry = state.telemetry || {};
	var service = state.service || {};
	var runtime = state.runtime || {};
	var metrics = state.metrics || {};
	var thermal = Array.isArray(telemetry.thermal) && telemetry.thermal.length ? telemetry.thermal[0] : null;

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '网关状态'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr' }, [cell('设备'), cell(state.device_id || telemetry.device_id)]),
			E('tr', { 'class': 'tr' }, [cell('队伍'), cell(state.team_name || telemetry.team_name)]),
			E('tr', { 'class': 'tr' }, [cell('Agent 服务'), E('td', { 'class': 'td' }, badge(service.running ? '运行中' : '未运行', !service.running))]),
			E('tr', { 'class': 'tr' }, [cell('控制模式'), E('td', { 'class': 'td' }, renderControlMode(runtime, ctx))]),
			E('tr', { 'class': 'tr' }, [cell('温度'), cell(thermal ? '%.1f °C'.format(thermal.temp_c) : '-')]),
			E('tr', { 'class': 'tr' }, [cell('CPU 使用率'), cell(metrics.cpu_usage_text)]),
			E('tr', { 'class': 'tr' }, [cell('网关运行时间'), cell(fmtDuration(metrics.uptime))]),
			E('tr', { 'class': 'tr' }, [cell('遥测更新时间'), cell(fmtTime(service.telemetry_last_ts))]),
			E('tr', { 'class': 'tr' }, [cell('遥测年龄'), E('td', { 'class': 'td' }, badge(fmtAge(service.telemetry_age_sec), service.telemetry_stale))])
		])
	]);
}

function renderInterfaces(state) {
	var telemetry = state.telemetry || {};
	var interfaces = telemetry.net_dev && telemetry.net_dev.interfaces || {};
	var names = Object.keys(interfaces).filter(function(name) {
		return name === 'br-lan' || name === 'eth0' || name === 'phy0-ap0';
	});

	var rows = names.map(function(name) {
		var item = interfaces[name] || {};

		return E('tr', { 'class': 'tr' }, [
			cell(name),
			cell(fmtBytes(item.rx_bytes)),
			cell(item.rx_packets),
			cell(fmtBytes(item.tx_bytes)),
			cell(item.tx_packets)
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 5 }, E('em', '暂无数据'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '接口流量'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '接口'),
				E('th', { 'class': 'th' }, '接收字节'),
				E('th', { 'class': 'th' }, '接收包数'),
				E('th', { 'class': 'th' }, '发送字节'),
				E('th', { 'class': 'th' }, '发送包数')
			])
		].concat(rows))
	]);
}

function isBlocked(state, ip) {
	var item = state.blacklist && state.blacklist[ip];
	return !!(item && item.blocked);
}

function isEffectiveBlocked(state, ip) {
	var item = state.blacklist && state.blacklist[ip];
	return !!(item && item.blocked && item.effective);
}

function renderClients(state, ctx) {
	var clients = state.clients || [];
	var rows = clients.map(function(client) {
		var ip = client.ip || '';
		var blacklistItem = ip ? state.blacklist && state.blacklist[ip] : null;
		var blocked = !!(blacklistItem && blacklistItem.blocked);
		var signal = client.signal || '-';
		var rate = client.tx_bitrate || client.rx_bitrate || '-';
		var disabled = !ip || ctx.busy;
		var monitorDevice = null;
		var monitorDevices = state.device_monitor && state.device_monitor.devices || [];
		for (var i = 0; i < monitorDevices.length; i++)
			if (lowerMac(monitorDevices[i].mac) === lowerMac(client.mac))
				monitorDevice = monitorDevices[i];
		var onlineTime = client.online && monitorDevice && monitorDevice.online_duration_sec != null ?
			fmtAge(monitorDevice.online_duration_sec) :
			(client.online ? client.online_time || '-' : '-');
		var onlineSource = client.online_time_source ? '（%s）'.format(client.online_time_source) : '';

		return E('tr', { 'class': 'tr' }, [
			cell(client.hostname || '-'),
			cell(ip || '-'),
			cell(client.mac || '-'),
			E('td', { 'class': 'td' }, badge(client.online ? '在线' : '离线', !client.online)),
			cell(onlineTime + onlineSource),
			E('td', { 'class': 'td' }, badge(blacklistText(blacklistItem), isEffectiveBlocked(state, ip))),
			cell(signal),
			cell(rate),
			E('td', { 'class': 'td' }, [
				blocked ?
					actionButton('解除', disabled, ctx.commandHandler('unblock_ip', ip)) :
					actionButton('禁止上网', disabled, ctx.commandHandler('block_ip', ip)),
				' ',
				actionButton('断开 WiFi', disabled || !client.online, ctx.commandHandler('disconnect_wifi', ip, client.mac))
			])
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 9 }, E('em', '暂无在线设备'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '在线设备'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '主机名'),
				E('th', { 'class': 'th' }, 'IP 地址'),
				E('th', { 'class': 'th' }, 'MAC 地址'),
				E('th', { 'class': 'th' }, '状态'),
				E('th', { 'class': 'th' }, '在线时长'),
				E('th', { 'class': 'th' }, '控制'),
				E('th', { 'class': 'th' }, '信号'),
				E('th', { 'class': 'th' }, '速率'),
				E('th', { 'class': 'th' }, '操作')
			])
		].concat(rows))
	]);
}

function renderBlacklist(state, ctx) {
	var blacklist = state.blacklist || {};
	var ips = Object.keys(blacklist).filter(function(ip) {
		return blacklist[ip] && blacklist[ip].blocked;
	}).sort();
	var rows = ips.map(function(ip) {
		var item = blacklist[ip] || {};
		var stateText = blacklistText(item);

		return E('tr', { 'class': 'tr' }, [
			cell(ip),
			E('td', { 'class': 'td' }, badge(stateText, item.blocked && item.effective)),
			cell(fmtTime(item.updated_at)),
			E('td', { 'class': 'td' }, actionButton('解除', ctx.busy, ctx.commandHandler('unblock_ip', ip)))
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 4 }, E('em', '当前没有被拦截的设备'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '黑名单'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, 'IP 地址'),
				E('th', { 'class': 'th' }, '状态'),
				E('th', { 'class': 'th' }, '更新时间'),
				E('th', { 'class': 'th' }, '操作')
			])
		].concat(rows))
	]);
}

function renderNetworkAudit(state, ctx) {
	var telemetry = state.telemetry || {};
	var openwrt = telemetry.openwrt || {};
	var live = state.live || {};
	var lan = live.lan || parseJson(openwrt.ifstatus_lan && openwrt.ifstatus_lan.stdout);
	var wan = live.wan || parseJson(openwrt.ifstatus_wan && openwrt.ifstatus_wan.stdout);
	var eth = live.ethDevice || {};
	var brLan = live.brLanDevice || {};
	var ethSummary = eth.speed ?
		'%s / 自协商 %s / 链路 %s'.format(eth.speed, eth.autoneg ? 'on' : 'off', eth.carrier ? 'yes' : 'no') :
		extractEthSummary(openwrt.ethtool_eth && openwrt.ethtool_eth.stdout);
	var assocCount = Array.isArray(live.wifiAssoc) ? live.wifiAssoc.length : null;
	var assoc = assocCount != null ? '%d 台客户端在线'.format(assocCount) : firstLine(openwrt.iwinfo_assoc && openwrt.iwinfo_assoc.stdout, '暂无关联设备');

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '网络审计'),
		E('div', { 'class': 'right' }, actionButton('执行网络审计', ctx.busy, ctx.commandHandler('network_audit'))),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr' }, [cell('LAN'), cell(brLan.carrier || lan.up ? firstIPv4(lan) : '未连接')]),
			E('tr', { 'class': 'tr' }, [cell('WAN'), cell(wan.up ? firstIPv4(wan) : '未连接')]),
			E('tr', { 'class': 'tr' }, [cell('默认网关'), cell(defaultGateway(wan))]),
			E('tr', { 'class': 'tr' }, [cell('以太网协商'), cell(ethSummary)]),
			E('tr', { 'class': 'tr' }, [cell('WiFi 关联'), cell(assoc)])
		])
	]);
}

function renderIot(iot) {
	iot = iot || {};
	var sensors = iot.sensors || [];
	var counts = iot.counts || {};
	var sensorRows = sensors.map(function(sensor) {
		return E('tr', { 'class': 'tr' }, [
			cell(sensor.sensor_id),
			cell('%.2f %s'.format(Number(sensor.cleaned_value || 0), sensor.unit || '')),
			cell('%.2f'.format(Number(sensor.avg_value || 0))),
			E('td', { 'class': 'td' }, badge(sensor.alert || '正常', !!sensor.alert)),
			cell(fmtTime(sensor.timestamp))
		]);
	});
	var alertRows = (iot.alerts || []).slice(0, 8).map(function(alert) {
		return E('tr', { 'class': 'tr' }, [
			cell(fmtTime(alert.timestamp)),
			cell(alert.sensor_id),
			cell(alert.alert),
			cell('%.2f %s'.format(Number(alert.raw_value || 0), alert.unit || '')),
			cell('%.2f'.format(Number(alert.avg_value || 0)))
		]);
	});

	if (!sensorRows.length)
		sensorRows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 5 }, E('em', iot.db_exists === false ? '暂无 IoT 数据库' : '暂无传感器数据'))]));
	if (!alertRows.length)
		alertRows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 5 }, E('em', '暂无告警'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', 'IoT 数据'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr' }, [cell('读数总数'), cell(counts.readings || 0)]),
			E('tr', { 'class': 'tr' }, [cell('传感器数量'), cell(counts.sensors || 0)]),
			E('tr', { 'class': 'tr' }, [cell('告警总数'), E('td', { 'class': 'td' }, badge(counts.alerts || 0, Number(counts.alerts || 0) > 0))])
		]),
		E('h4', '最新传感器'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '传感器'),
				E('th', { 'class': 'th' }, '当前值'),
				E('th', { 'class': 'th' }, '滑动平均'),
				E('th', { 'class': 'th' }, '状态'),
				E('th', { 'class': 'th' }, '时间')
			])
		].concat(sensorRows)),
		E('h4', '告警记录'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '时间'),
				E('th', { 'class': 'th' }, '传感器'),
				E('th', { 'class': 'th' }, '告警'),
				E('th', { 'class': 'th' }, '原始值'),
				E('th', { 'class': 'th' }, '平均值')
			])
		].concat(alertRows))
	]);
}

function renderCommands(state) {
	var commands = state.recent_commands || [];
	var rows = commands.slice(-8).reverse().map(function(item) {
		var req = item.request || {};
		var res = item.response || {};

		return E('tr', { 'class': 'tr' }, [
			cell(fmtTime(item.logged_at)),
			cell(commandName(req.command || res.command)),
			cell(commandTarget(item)),
			E('td', { 'class': 'td' }, badge(res.ok ? '成功' : '失败', !res.ok)),
			cell(commandMode(item)),
			cell(res.request_id || req.request_id),
			cell(item.duration_ms != null ? '%.2f ms'.format(Number(item.duration_ms)) : '-')
		]);
	});

	if (!rows.length)
		rows.push(E('tr', { 'class': 'tr' }, [E('td', { 'class': 'td center', 'colspan': 7 }, E('em', '暂无记录'))]));

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', '操作日志'),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th' }, '时间'),
				E('th', { 'class': 'th' }, '操作'),
				E('th', { 'class': 'th' }, '对象'),
				E('th', { 'class': 'th' }, '结果'),
				E('th', { 'class': 'th' }, '模式'),
				E('th', { 'class': 'th' }, '请求 ID'),
				E('th', { 'class': 'th' }, '耗时')
			])
		].concat(rows))
	]);
}

function renderState(state, iot, ctx) {
	if (!state || !state.device_id)
		return [
			E('h2', '智能网关 Edge'),
			E('div', { 'class': 'cbi-section' }, E('p', {}, E('em', '暂无数据')))
		];

	return [
		E('h2', '智能网关 Edge'),
		renderSummary(state, ctx),
		renderInterfaces(state),
		renderHardwareMonitor(state, ctx),
		renderDeviceMonitor(state, ctx),
		renderClients(state, ctx),
		renderNetworkAudit(state, ctx),
		renderIot(iot),
		renderBlacklist(state, ctx),
		renderCommands(state)
	];
}

function replaceChildren(node, children) {
	while (node.firstChild)
		node.removeChild(node.firstChild);

	for (var i = 0; i < children.length; i++)
		node.appendChild(children[i]);
}

return view.extend({
	busy: false,
	container: null,
	iot: {},

	commandHandler: function(action, ip, mac) {
		return L.bind(function(ev) {
			var label = commandName(action);

			if ((action === 'block_ip' || action === 'unblock_ip' || action === 'disconnect_wifi') && !ip)
				return;

			if (!confirm(ip ? '%s %s ?'.format(label, ip) : '%s ?'.format(label)))
				return;

			this.busy = true;
			if (action === 'disconnect_wifi' && mac) {
				ev.currentTarget.classList.add('spinning');
				ev.currentTarget.disabled = true;
				ev.currentTarget.blur();

				return network.getWifiNetworks().then(function(networks) {
					for (var i = 0; i < networks.length; i++)
						if (networks[i].getIfname && networks[i].getIfname() === 'phy0-ap0')
							return networks[i].disconnectClient(mac, true, 5, 60000);

					throw new Error('未找到 phy0-ap0 无线网络');
				}).then(L.bind(function() {
					ui.addNotification(null, E('p', '已调用原生 LuCI WiFi 断开：%s'.format(mac)), 'info');
				}, this)).catch(function(err) {
					ui.addNotification(null, E('p', err.message));
				}).finally(L.bind(function() {
					this.busy = false;
					return this.refreshState(this.container);
				}, this));
			}

			return fs.exec_direct('/usr/libexec/edge-agent-command', ip ? [action, ip] : [action], 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : '命令执行失败');

				ui.addNotification(null, E('p', ip ? '%s 已提交：%s'.format(label, ip) : '%s 已提交'.format(label)), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	modeHandler: function(mode) {
		return L.bind(function(ev) {
			var real = mode === 'real';
			var text = real ?
				'切换到真实控制模式？之后拉黑/解除会直接写入防火墙并影响设备联网。' :
				'切换到模拟模式？之后拉黑/解除只记录结果，不实际写入防火墙。';

			if (!confirm(text))
				return;

			this.busy = true;
			return fs.exec_direct('/usr/libexec/edge-agent-command', ['set_control_mode', mode], 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : '模式切换失败');

				ui.addNotification(null, E('p', real ? '已切换为真实控制模式' : '已切换为模拟模式'), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	monitorHandler: function(action, value) {
		return L.bind(function() {
			var args;
			var text;

			if (action === 'enable') {
				args = ['set_device_monitor', 'enable'];
				text = '启用设备离线提醒？';
			}
			else if (action === 'disable') {
				args = ['set_device_monitor', 'disable'];
				text = '关闭设备离线提醒？';
			}
			else if (action === 'grace_sec') {
				args = ['set_device_monitor', 'grace_sec', value || '90'];
				text = '调整离线提醒宽限时间为 %s 秒？'.format(value || '90');
			}
			else {
				return;
			}

			if (!confirm(text))
				return;

			this.busy = true;
			return fs.exec_direct('/usr/libexec/edge-agent-command', args, 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : '设备离线提醒设置失败');

				ui.addNotification(null, E('p', '设备离线提醒设置已提交，Agent 会自动重启生效。'), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	hardwareMonitorHandler: function(action) {
		return L.bind(function() {
			var args;
			var text;

			if (action === 'enable') {
				args = ['set_hardware_monitor', 'enable'];
				text = '启用外拓硬件监测？默认仍不会真实拉 GPIO，除非配置允许控制且当前不是模拟模式。';
			}
			else if (action === 'disable') {
				args = ['set_hardware_monitor', 'disable'];
				text = '关闭外拓硬件监测？';
			}
			else if (action === 'auto' || action === 'manual') {
				args = ['set_hardware_monitor', action];
				text = '切换外拓硬件模式为 %s？'.format(action);
			}
			else if (action === 'control_on') {
				args = ['set_hardware_monitor', 'control_on'];
				text = '允许外拓硬件真实 GPIO 控制？只有在真实控制模式下，手动/自动风机才会拉 GPIO。';
			}
			else if (action === 'control_off') {
				args = ['set_hardware_monitor', 'control_off'];
				text = '关闭外拓硬件真实 GPIO 控制？之后只读状态和事件仍可用。';
			}
			else {
				return;
			}

			if (!confirm(text))
				return;

			this.busy = true;
			return fs.exec_direct('/usr/libexec/edge-agent-command', args, 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : '外拓硬件设置失败');

				ui.addNotification(null, E('p', '外拓硬件设置已提交，Agent 会自动重启生效。'), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	hardwareThresholdHandler: function(kind, input) {
		return L.bind(function() {
			var thresholdC = Number(input && input.value);
			var thresholdMilliC;
			var payload;
			var label = kind === 'alarm' ? '报警灯' : '风扇';

			if (!isFinite(thresholdC) || thresholdC < -55 || thresholdC > 125) {
				ui.addNotification(null, E('p', label + '阈值需要在 -55 到 125 °C 之间。'));
				return;
			}

			thresholdMilliC = Math.round(thresholdC * 1000);
			payload = kind === 'alarm' ? JSON.stringify({
				alarm_on_temp_milli_c: thresholdMilliC,
				alarm_off_temp_milli_c: thresholdMilliC
			}) : JSON.stringify({
				fan_on_temp_milli_c: thresholdMilliC,
				fan_off_temp_milli_c: thresholdMilliC
			});

			if (!confirm('将%s触发阈值设置为 %.1f °C？'.format(label, thresholdC)))
				return;

			this.busy = true;
			return fs.exec_direct('/usr/libexec/edge-agent-command', ['set_hardware_monitor', payload], 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : label + '阈值设置失败');

				ui.addNotification(null, E('p', label + '阈值已提交，Agent 会自动重启生效。'), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	hardwareOutputHandler: function(on, target) {
		return L.bind(function() {
			var outputTarget = target === 'alarm' ? 'alarm' : 'fan';
			var label = outputTarget === 'alarm' ? '报警灯' : '风扇';

			if (!confirm((on ? '确认手动打开' : '确认手动关闭') + label + '继电器？'))
				return;

			this.busy = true;
			return fs.exec_direct('/usr/libexec/edge-agent-command', ['set_hardware_output', on ? 'on' : 'off', outputTarget], 'json').then(L.bind(function(res) {
				if (!res || !res.ok)
					throw new Error(res && res.error ? res.error : '外拓硬件输出失败');

				ui.addNotification(null, E('p', '已提交' + label + (on ? '打开' : '关闭') + '命令'), 'info');
			}, this)).catch(function(err) {
				ui.addNotification(null, E('p', err.message));
			}).finally(L.bind(function() {
				this.busy = false;
				return this.refreshState(this.container);
			}, this));
		}, this);
	},

	loadState: function() {
		return L.resolveDefault(fs.exec_direct('/usr/libexec/luci-2k0300-status', null, 'json'), {}).then(function(boardMetrics) {
			return Promise.all([
				L.resolveDefault(fs.exec_direct('/usr/libexec/edge-agent-fast-status', ['5'], 'json'), {}),
				L.resolveDefault(callSystemBoard(), {}),
				L.resolveDefault(callSystemInfo(), {}),
				L.resolveDefault(callNetworkInterfaceDump(), []),
				L.resolveDefault(callNetworkDeviceStatus('br-lan'), {}),
				L.resolveDefault(callNetworkDeviceStatus('eth0'), {}),
				L.resolveDefault(callNetworkDeviceStatus('phy0-ap0'), {}),
				L.resolveDefault(callDHCPLeases(), {}),
				L.resolveDefault(callHostHints(), {}),
				L.resolveDefault(callWifiAssoc('phy0-ap0'), []),
				L.resolveDefault(fs.trimmed('/sys/class/thermal/thermal_zone0/temp'), null)
			]).then(function(results) {
				return {
					state: buildState({
						edge: results[0],
						board: results[1],
						system: results[2],
						interfaces: results[3],
						brLanDevice: results[4],
						ethDevice: results[5],
						wifiDevice: results[6],
						dhcp: results[7],
						hints: results[8],
						wifiAssoc: results[9],
						temperature: results[10],
						boardMetrics: boardMetrics
					}),
					iot: this.iot || {}
				};
			}.bind(this));
		}.bind(this));
	},

	refreshState: function(container) {
		return this.loadState().then(L.bind(function(data) {
			replaceChildren(container, renderState(data.state, data.iot, this));
		}, this)).catch(function(err) {
			ui.addNotification(null, E('p', err.message));
		});
	},

	refreshIot: function(container) {
		return fs.exec_direct('/usr/libexec/edge-agent-iot-status', ['8'], 'json').then(L.bind(function(iot) {
			this.iot = iot || {};
			return this.refreshState(container);
		}, this)).catch(function(err) {
			ui.addNotification(null, E('p', err.message));
		});
	},

	load: function() {
		return this.loadState();
	},

	render: function(data) {
		data = data || { state: {}, iot: {} };
		this.container = E('div', {}, renderState(data.state, data.iot, this));

		window.setTimeout(L.bind(this.refreshIot, this, this.container), 0);
		poll.add(L.bind(this.refreshState, this, this.container), 5);
		poll.add(L.bind(this.refreshIot, this, this.container), 30);

		return this.container;
	},

	handleSaveApply: null,
	handleSave: null,
	handleReset: null
});
