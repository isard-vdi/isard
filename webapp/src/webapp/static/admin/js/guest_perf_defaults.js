// Buffered disk_cache is incompatible with disk_io="native" (API + engine enforce it too).
var GUEST_PERF_BUFFERED_CACHES = ['writethrough', 'writeback', 'unsafe'];

$(document).ready(function () {
    loadGuestPerfDefaults();

    $('#btn-edit-guest-perf-defaults').off('click').on('click', function () {
        $.ajax({
            type: 'GET',
            url: '/api/v4/admin/items/guest-perf-defaults',
            contentType: 'application/json'
        }).done(function (resp) {
            var values = (resp && resp.values) || {};
            var spec = (resp && resp.spec) || {};
            $('.guest-perf-default').each(function () {
                var $sel = $(this);
                var key = $sel.data('perf-key');
                var allowed = (spec[key] && spec[key].values) || ['default'];
                $sel.empty();
                allowed.forEach(function (v) {
                    var label = (v === 'default') ? 'Default' : v;
                    $sel.append($('<option>').val(v).text(label));
                });
                var current = values[key] || 'default';
                if (allowed.indexOf(current) === -1) { current = 'default'; }
                $sel.val(current);
            });
            guestPerfApplyCacheIoGuard();
            $('#modalEditGuestPerfDefaults').modal({
                backdrop: 'static',
                keyboard: false
            }).modal('show');
        }).fail(function (data) {
            new PNotify({
                title: 'Could not load guest performance defaults',
                text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
                type: 'error',
                hide: true,
                delay: 5000,
                icon: 'fa fa-warning',
                addclass: 'pnotify-center'
            });
        });
    });

    $(document).on('change', '.guest-perf-default[data-perf-key="disk_cache"], .guest-perf-default[data-perf-key="disk_io"]', function () {
        guestPerfApplyCacheIoGuard();
    });

    $('#guestPerfDefaultsSend').off('click').on('click', function () {
        var notice = new PNotify({
            text: 'Updating guest performance defaults...',
            hide: false,
            opacity: 1,
            icon: 'fa fa-spinner fa-pulse'
        });
        var data = {};
        $('.guest-perf-default').each(function () {
            var $sel = $(this);
            data[$sel.data('perf-key')] = $sel.val();
        });
        $.ajax({
            url: '/api/v4/admin/item/guest-perf-defaults',
            method: 'PUT',
            contentType: 'application/json',
            data: JSON.stringify(data)
        }).done(function () {
            $('#modalEditGuestPerfDefaults').modal('hide');
            loadGuestPerfDefaults();
            notice.update({
                title: 'Guest performance defaults updated successfully',
                text: '',
                hide: true,
                type: 'success',
                opacity: 0.9,
                icon: 'fa fa-check'
            });
        }).fail(function (data) {
            notice.update({
                title: 'ERROR updating guest performance defaults',
                text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
                type: 'error',
                hide: true,
                delay: 5000,
                icon: 'fa fa-warning',
                opacity: 1
            });
        });
    });
});

function loadGuestPerfDefaults() {
    var $body = $('#table-guest-perf-defaults tbody');
    $body.html('<tr><td><i class="fa fa-spinner fa-pulse"></i></td></tr>');
    $.ajax({
        type: 'GET',
        url: '/api/v4/admin/items/guest-perf-defaults',
        contentType: 'application/json'
    }).done(function (resp) {
        var values = (resp && resp.values) || {};
        var spec = (resp && resp.spec) || {};
        var html = '';
        Object.keys(spec).forEach(function (key) {
            var label = (spec[key] && spec[key].label) || key;
            var val = values[key] || 'default';
            var shown = (val === 'default') ? 'Default' : val;
            html += '<tr><td><b>' + escapeHtmlGuestPerf(label) + '</b></td>' +
                '<td>' + escapeHtmlGuestPerf(shown) + '</td></tr>';
        });
        $body.html(html || '<tr><td>No options available</td></tr>');
    }).fail(function () {
        $body.html('<tr><td class="text-danger">Failed to load guest performance defaults</td></tr>');
    });
}

function guestPerfApplyCacheIoGuard() {
    var cache = $('.guest-perf-default[data-perf-key="disk_cache"]').val();
    var $io = $('.guest-perf-default[data-perf-key="disk_io"]');
    var $native = $io.find('option[value="native"]');
    var buffered = GUEST_PERF_BUFFERED_CACHES.indexOf(cache) !== -1;
    if (buffered) {
        if ($io.val() === 'native') {
            $io.val('io_uring');
            $('#guestPerfDiskIoHint').show();
        }
        $native.prop('disabled', true);
    } else {
        $native.prop('disabled', false);
        $('#guestPerfDiskIoHint').hide();
    }
}

function escapeHtmlGuestPerf(text) {
    if (text === null || text === undefined) return '';
    return String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}
