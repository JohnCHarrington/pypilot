/*
#   Copyright (C) 2026 Sean D'Epagnier
#
# This Program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation; either
# version 3 of the License, or (at your option) any later version.
*/

// The Bluetooth page: BLE settings, the pending trust request and the
// trusted clients, all through the ble.* values.
//
// Client names and addresses come from untrusted BLE peers: they are only
// ever inserted with .text() / .val(), never as HTML.

var _ = function(msg) { return msg; };

var ble_page = {
    now: function() { return Date.now() / 1000; },  // wall clock, unix seconds
    tick: function() {},  // refresh the trust request's time left
    confirm: function(question) { return window.confirm(question); }
};

// a unix time as local date and time, or never
function ble_time(t) {
    if (typeof t != 'number')
        return _('never');
    return new Date(t * 1000).toLocaleString();
}

// seconds left until expires (unix time) as m:ss
function ble_time_left(expires, now) {
    var left = Math.max(0, Math.floor(expires - now));
    var seconds = left % 60;
    return Math.floor(left / 60) + ':' + (seconds < 10 ? '0' : '') + seconds;
}

var ble_watch_names = ['ble.enabled', 'ble.name', 'ble.max_clients', 'ble.status', 'ble.identity',
                       'ble.sessions', 'ble.trust.request', 'ble.trust.code', 'ble.trust.clients'];

$(document).ready(function() {
    $('#connection').text('N/A');
    var socket = io.connect(location.protocol + '//' + document.domain + ':' + pypilot_web_port);

    function pypilot_watch(name, period=true) {
        socket.emit('pypilot', 'watch={' + JSON.stringify(name) + ':' + JSON.stringify(period) + '}');
    }

    function pypilot_set(name, value) {
        socket.emit('pypilot', name + '=' + JSON.stringify(value));
    }

    // show a value in an input unless the user is editing it
    function show_input(selector, value) {
        var input = $(selector);
        if (!input.is(':focus'))
            input.val(value);
    }

    var show = {
        'ble.enabled': function(value) { $('#ble_enabled').prop('checked', !!value); },
        'ble.name': function(value) { show_input('#ble_name', value); },
        'ble.max_clients': function(value) { show_input('#ble_max_clients', value); },
        'ble.status': function(value) { $('#ble_status').text(value); },
        'ble.identity': function(value) { $('#ble_identity').text(value); },
        'ble.trust.request': function(value) { request = value && typeof value == 'object' ? value : null; show_request(); },
        'ble.trust.code': function(value) { $('#ble_trust_code').text(value); },
        'ble.trust.clients': function(value) { clients = Array.isArray(value) ? value : []; show_clients(); },
        'ble.sessions': function(value) { sessions = Array.isArray(value) ? value : []; show_clients(); }
    };

    var clients = [], sessions = [];
    function show_clients() {
        var connected = {};
        for (var i = 0; i < sessions.length; i++)
            if (sessions[i])
                connected[sessions[i].id] = true;
        var tbody = $('#ble_clients tbody');
        tbody.empty();
        for (var i = 0; i < clients.length; i++) {
            var client = clients[i];
            if (!client || typeof client != 'object')
                continue;
            var row = $('<tr>');
            row.append($('<td>').text(client.name || ''));
            row.append($('<td>').text(client.address || ''));
            row.append($('<td>').text(ble_time(client.trusted)));
            row.append($('<td>').text(connected[client.id] ? _('connected now') : ble_time(client.last_connected)));
            var revoke = $('<button class="w3-button w3-small w3-border">').text(_('Revoke trust'));
            revoke.click(function(client) {
                return function() {
                    if (ble_page.confirm(_('Revoke trust for') + ' ' + (client.name || client.id) + '?'))
                        pypilot_set('ble.trust.revoke', client.id);
                };
            }(client));
            row.append($('<td>').append(revoke));
            tbody.append(row);
        }
        var any = tbody.children().length > 0;
        $('#ble_clients').toggle(any);
        $('#ble_no_clients').toggle(!any);
    }

    // the pending trust request, or null
    var request = null;
    function show_request() {
        $('#ble_request').toggle(!!request);
        if (!request)
            return;
        $('#ble_request_name').text(request.name || '');
        $('#ble_request_address').text(request.address || '');
        ble_page.tick();
    }

    ble_page.tick = function() {
        if (request && typeof request.expires == 'number')
            $('#ble_time_left').text(ble_time_left(request.expires, ble_page.now()));
    };
    setInterval(function() { ble_page.tick(); }, 1000);

    $('#ble_deny').click(function() {
        // deny by address, so a late tap can't deny a newer request from someone else
        if (request)
            pypilot_set('ble.trust.deny', request.address || true);
    });

    $('#ble_enabled').change(function() {
        pypilot_set('ble.enabled', $(this).prop('checked'));
    });
    $('#ble_name').change(function() {
        pypilot_set('ble.name', $(this).val());
    });
    $('#ble_max_clients').change(function() {
        var max_clients = parseInt($(this).val(), 10);
        if (Number.isFinite(max_clients))
            pypilot_set('ble.max_clients', max_clients);
    });

    socket.on('pypilot_values', function(msg) {
        $('#connection').text(_('Connected'));
        var values = JSON.parse(msg);
        $('#ble_waiting').hide();
        var available = 'ble.status' in values;
        $('#ble_unavailable').toggle(!available);
        $('#ble_controls').toggle(available);
        if (available)
            // the web server's client to pypilot may have just (re)connected
            for (var i = 0; i < ble_watch_names.length; i++)
                pypilot_watch(ble_watch_names[i]);
    });

    socket.on('pypilot_disconnect', function() {
        $('#connection').text(_('Disconnected'));
    });

    socket.on('pypilot', function(msg) {
        var data = JSON.parse(msg);
        for (var name in data)
            if (name in show)
                show[name](data[name]);
    });
});
