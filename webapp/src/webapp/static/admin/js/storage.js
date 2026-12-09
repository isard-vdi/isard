//   Copyright © 2017-2024 Josep Maria Viñolas Auquer, Alberto Larraz Dalmases, Miriam Melina Gamboa Valdez
//
//   This file is part of IsardVDI.
//
//   IsardVDI is free software: you can redistribute it and/or modify
//   it under the terms of the GNU Affero General Public License as published by
//   the Free Software Foundation, either version 3 of the License, or (at your
//   option) any later version.
//
//   IsardVDI is distributed in the hope that it will be useful, but WITHOUT ANY
//   WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
//   FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
//   details.
//
//   You should have received a copy of the GNU Affero General Public License
//   along with IsardVDI. If not, see <https://www.gnu.org/licenses/>.
//
// SPDX-License-Identifier: AGPL-3.0-or-later

function storageOtherStatus (value) {
  return value && value !== 'none' ? value : null
}

function storageGlobalActionUrl (action, status) {
  const target = storageOtherStatus(status)
  return target ? `/api/v4/items/storage/${action}/${encodeURIComponent(target)}` : null
}

function getGroupParam() {
  return window.location.href.slice(window.location.href.indexOf('?') + 1).split('searchStorageId=')[1];
}

$(document).ready(function () {
  $template = $(".template-storage-detail");
  storagesMaintenance = null;
  storagesOtherTable = null;
  $('#status').attr('disabled', 'disabled')
  addCheckboxListeners();
  addRadioButtonsListeners();
  addSelectMethodListeners();

  // populate the filter select before initial_filters() so its removal of
  // the category option takes effect instead of being a no-op
  const filter_list = ['category', 'user', 'parent', 'path'];
  const options = filter_list.map(item => `<option value="${item}">${item.charAt(0).toUpperCase() + item.slice(1).replace(/_/g, ' ')}</option>`);
  $('#filter-select').append(options.join(''));

  // set the filter box category on loading the document
  if (!getGroupParam()) {
    initial_filters();
  }

  // Storage ready table
  let tableId = '#storage'
  storage_ready = createDatatable(tableId, 'ready', function () {
    let searchStorageId = getGroupParam()
    if (searchStorageId) {
      storage_ready.column(4).search(searchStorageId).draw();
      $(tableId + ' tfoot input').eq(3).val(searchStorageId);
    }
  })
  $(tableId + " tbody").off('click').on('click', 'button', function () {
    let tr = $(this).closest("tr")
    let row = storage_ready.row(tr)
    switch ($(this).attr('id')) {
      case 'btn-details':
        showRowDetails(storage_ready, tr, row);
        break;
      case 'btn-info':
        var storageId = $(this).data('id');
        openStorageSearchModal(storageId);
        break;
    }
  })

  // Storage maintenance table. Always loaded — storages with a chain in
  // flight (sparsify / find / convert / move / increase / …) sit here so
  // admins can see them transition without having to pick a status from
  // the "Other status" dropdown below. The ``storage`` SocketIO event
  // from change-handler moves rows in and out of this table as their
  // status flips between ``ready`` (top table), ``maintenance`` (this
  // table), and any other status (bottom table).
  let maintenanceTableId = '#storagesMaintenance'
  storagesMaintenance = createDatatable(maintenanceTableId, 'maintenance', function () {
    let searchStorageId = getGroupParam()
    if (searchStorageId) {
      storagesMaintenance.column(4).search(searchStorageId).draw();
      $(maintenanceTableId + ' tfoot input').eq(3).val(searchStorageId);
    }
  })
  $(maintenanceTableId + " tbody").off('click').on('click', 'button', function () {
    let tr = $(this).closest("tr")
    let row = storagesMaintenance.row(tr)
    switch ($(this).attr('id')) {
      case 'btn-details':
        showRowDetails(storagesMaintenance, tr, row);
        break;
      case 'btn-info':
        var storageId = $(this).data('id');
        openStorageSearchModal(storageId);
        break;
    }
  })

  // Other storage status dropdown populate.
  // Exclude ``ready`` and ``maintenance`` — they have their own dedicated
  // tables above, so showing them here would be redundant.
  $.ajax({
    type: "GET",
    url: "/api/v4/admin/item/storage/status",
    success: function (data) {
      $('#status').removeAttr('disabled')
      let notShownStatus = ['ready', 'maintenance']
      let status = data.filter((s) => !notShownStatus.includes(s.status))
      $.each(status, function (index, currentStatus) {
        if (currentStatus.status) {
          $('#status').append($('<option>', {
            value: currentStatus.status,
            id: currentStatus.status,
            text: `${currentStatus.status} (${currentStatus.count} items)`
          }));
        }
      })
    }
  });

  otherTableStatus = null

  // Other status table
  $('#status').on('change', (event) => {
    otherTableStatus = storageOtherStatus(event.target.value)
    $('.mactionsStorage[selectedTableId="storagesOtherTable"]').attr("status", otherTableStatus || "")
    let tableId = '#storagesOtherTable'
    if ($.fn.dataTable.isDataTable(tableId)) {
      $(tableId).DataTable().destroy();
      $(tableId).empty()
    }
    if (!otherTableStatus) {
      storagesOtherTable = null
      return
    }

    storagesOtherTable = createDatatable(tableId, otherTableStatus, function () {
      let searchStorageId = getGroupParam()
      if (searchStorageId) {
        storagesOtherTable.column(4).search(searchStorageId).draw();
        $(tableId + ' tfoot input').eq(3).val(searchStorageId);
      }
    })

    $(tableId + " tbody").off('click').on('click', 'button', function () {
      let tr = $(this).closest("tr")
      let row = storagesOtherTable.row(tr)
      switch ($(this).attr('id')) {
        case 'btn-details':
          showRowDetails(storagesOtherTable, tr, row);
          break;
        case 'btn-info':
          var storageId = $(this).data('id');
          openStorageSearchModal(storageId);
          break;
      }
    })
  })

  // Pending-action filter: load the disks carrying a given pending action,
  // oldest first, read by index from the pending route (options in the template).
  $('#pending_action').on('change', function () {
    const action = $(this).val();
    const tableId = '#storagesPendingTable';
    if ($.fn.dataTable.isDataTable(tableId)) {
      $(tableId).DataTable().destroy();
      $(tableId).empty();
    }
    if (action === 'none') return;
    storagesPendingTable = createDatatable(
      tableId, 'ready', null, `/api/v4/admin/items/storage/pending/${action}`
    );
    $(tableId + ' tbody').off('click').on('click', 'button', function () {
      let tr = $(this).closest('tr');
      let row = storagesPendingTable.row(tr);
      switch ($(this).attr('id')) {
        case 'btn-details':
          showRowDetails(storagesPendingTable, tr, row);
          break;
        case 'btn-info':
          openStorageSearchModal($(this).data('id'));
          break;
      }
    });
  });

  $('.mactionsStorage').on('change', function () {
    let action = $(this).val();
    let actionText = $(this).find('option:selected').text();
    let status = $(this).attr('status')
    let tableId = '#' + $(this).attr('selectedTableId')
    if (!$.fn.dataTable.isDataTable(tableId) || !storageOtherStatus(status)) {
      $('.mactionsStorage option[value="none"]').prop("selected", true);
      new PNotify({
        title: 'Select a status first',
        text: `'${actionText}' runs on the disks of the table, and the table is empty.`,
        type: 'info', hide: true, delay: 5000, opacity: 1
      });
      return;
    }
    let reloadTable = () => $(tableId).DataTable().ajax.reload(null, false)
    let appliedFilter = $(tableId).DataTable().search();

    if (action === 'dig-holes' && !appliedFilter) {
      $('.mactionsStorage option[value="none"]').prop("selected", true);
      new PNotify({
        title: 'Filter the table first',
        text: `'${actionText}' runs on the disks a filter selects, at most ${DIG_HOLES_BATCH_MAX} at once.`,
        type: 'info', hide: true, delay: 5000, opacity: 1
      });
      return;
    }

    if (appliedFilter) {
      let ids = []
      $(tableId).DataTable().rows({ filter: 'applied' }).every(function () {
        ids.push(this.data().id);
      })
      if (action === 'dig-holes' && ids.length > DIG_HOLES_BATCH_MAX) {
        $('.mactionsStorage option[value="none"]').prop("selected", true);
        new PNotify({
          title: 'Too many disks',
          text: `The filter selects ${ids.length} disks; '${actionText}' takes at most ${DIG_HOLES_BATCH_MAX} at once. Narrow the filter.`,
          type: 'info', hide: true, delay: 5000, opacity: 1
        });
        return;
      }
      let confirmText = "The action '" + escapeHtmlText(actionText) + "' will be performed in " + ids.length + " storages. Are you sure?";
      if (action === 'dig-holes') {
        confirmText += '<br><br><label><input type="checkbox" class="bulk-dig-verify"> Verify the content (reads each disk twice; forced on for a base its children read)</label>';
      }
      new PNotify({
        title: "Confirmation Needed",
        text: confirmText,
        text_escape: false,
        hide: false,
        opacity: 0.9,
        type: "error",
        confirm: {
          confirm: true
        },
        buttons: {
          closer: false,
          sticker: false
        },
        history: {
          history: false
        },
        addclass: 'pnotify-center-large',
        width: '550'
      }).get().on('pnotify.confirm', function () {
        document.body.classList.add('loading-cursor')
        var verify = action === 'dig-holes' && $(this).find('.bulk-dig-verify').is(':checked');
        var notify = new PNotify();
        $.ajax({
          type: "PUT",
          url: `/api/v4/items/storage/${action}`,
          data: JSON.stringify(action === 'dig-holes' ? { ids: ids, verify: verify } : { ids: ids }),
          contentType: "application/json",
          success: function (data) {
            document.body.classList.remove('loading-cursor')
            $('.mactionsStorage option[value="none"]').prop("selected", true);
            $('thead #select-all').prop("checked", false);
            if (data && Array.isArray(data.results)) {
              const report = storageBatchReport(data);
              notify.update({
                title: `Action queued: ${action}`,
                text: report.text,
                text_escape: false,
                type: report.refused ? 'info' : 'success',
                hide: !report.refused,
                delay: 4000,
                opacity: 1
              });
            } else {
              notify.update({
                title: `Action queued: ${action}`,
                text: `Queued ${action} on ${ids.length} storage(s). Rows will refresh as the operation progresses.`,
                type: 'success',
                hide: true,
                delay: 4000,
                icon: 'fa fa-success',
                opacity: 1
              });
            }
            reloadTable();
          },
          error: function (xhr) {
            document.body.classList.remove('loading-cursor')
            $('.mactionsStorage option[value="none"]').prop("selected", true);
            notify.update({
              title: "ERROR " + action + " storage(s)",
              text: xhr.responseJSON ? xhr.responseJSON.description : "Something went wrong",
              hide: true,
              delay: 3000,
              icon: 'fa fa-alert-sign',
              opacity: 1,
              type: 'error'
            });
          }
        })
      }).on('pnotify.cancel', function () {
        $('.mactionsStorage option[value="none"]').prop("selected", true);
      })
      // No rows selected will perform the action over all table data
    } else {
      new PNotify({
        title: 'Warning!',
        text: "You are about to perform the action '" + escapeHtmlText(actionText) + "' in all the storages in the table!\nPlease write <b>\"I'm aware\"</b> in order to confirm the action",
        text_escape: false,
        hide: false,
        opacity: 0.9,
        type: 'error',
        confirm: {
          confirm: true,
          prompt: true,
          prompt_multi_line: false,
          buttons: [
            {
              text: "Ok",
              addClass: "",
              promptTrigger: true,
              click: function (notice, value) {
                if (value == "I'm aware") {
                  notice.remove();
                  document.body.classList.add('loading-cursor')
                  var notify = new PNotify();
                  $.ajax({
                    type: "PUT",
                    url: storageGlobalActionUrl(action, status),
                    contentType: "application/json",
                    success: function (data) {
                      document.body.classList.remove('loading-cursor')
                      $('.mactionsStorage option[value="none"]').prop("selected", true);
                      $('thead #select-all').prop("checked", false);
                      if (data && data.accepted !== undefined) {
                        notify.update({
                          title: storageNoticeHtml(`Action accepted: ${action}`),
                          title_escape: false,
                          text: storageBatchAccepted(action, data),
                          text_escape: false,
                          type: 'info',
                          hide: true,
                          delay: 6000,
                          opacity: 1
                        });
                      } else if (data && Array.isArray(data.results)) {
                        const report = storageBatchReport(data);
                        notify.update({
                          title: `Action queued: ${action}`,
                          text: report.text,
                          text_escape: false,
                          type: report.refused ? 'info' : 'success',
                          hide: !report.refused,
                          delay: 4000,
                          opacity: 1
                        });
                      } else {
                        notify.update({
                          title: `Action queued: ${action}`,
                          text: `Queued ${action} on ALL storage(s). Rows will refresh as the operation progresses.`,
                          type: 'success',
                          hide: true,
                          delay: 4000,
                          icon: 'fa fa-success',
                          opacity: 1
                        });
                      }
                      reloadTable();
                    },
                    error: function (data) {
                      document.body.classList.remove('loading-cursor')
                      $('.mactionsStorage option[value="none"]').prop("selected", true);
                      notify.update({
                        title: "ERROR " + action + " storage(s)",
                        text: data.responseJSON ? data.responseJSON.description : "Something went wrong",
                        hide: true,
                        delay: 3000,
                        icon: 'fa fa-alert-sign',
                        opacity: 1,
                        type: 'error'
                      });
                    }
                  })
                }
              }
            },
            {
              text: "Cancel",
              addClass: "",
              click: function (notice) {
                notice.remove();
                $('.mactionsStorage option[value="none"]').prop("selected", true);
              }
            }]
        },
        buttons: {
          closer: false,
          sticker: false
        },
        history: {
          history: false
        },
        addclass: 'pnotify-center-large',
        width: '550'
      })
    }
  });

  // storagesDuplicatedUUID status dropdown populate
  $.ajax({
    type: "GET",
    url: "/api/v4/items/storage/storages_with_uuid/status",
    success: function (data) {
      $('#uuid_status').removeAttr('disabled')
      let notShownStatus = []
      let uuid_status = data.filter((s) => !notShownStatus.includes(s.status))
      $('#uuid_status').append($('<option>', {
        value: "all",
        id: "all",
        text: `All (${uuid_status.reduce((acc, curr) => acc + curr.count, 0)} items)`
      }));
      $.each(uuid_status, function (index, currentStatus) {
        if (currentStatus.status) {
          $('#uuid_status').append($('<option>', {
            value: currentStatus.status,
            id: currentStatus.status,
            text: `${currentStatus.status} (${currentStatus.count} items)`
          }));
        }
      })
    }
  });

  // storagesDuplicatedUUID
  $('#uuid_status').on('change', (event) => {
    let uuidStatus = event.target.value
    let tableId = '#storagesUUID'
    if ($.fn.dataTable.isDataTable(tableId)) {
      $(tableId).DataTable().destroy();
      $(tableId).empty()
    }

    let uuidUrl = uuidStatus === 'all'
      ? '/api/v4/items/storage/storages_with_uuid'
      : `/api/v4/items/storage/storages_with_uuid/${encodeURIComponent(uuidStatus)}`
    storagesUUID = $(tableId).DataTable({
      ajax: {
        url: uuidUrl,
        contentType: 'application/json',
        type: 'GET',
      },
      sAjaxDataProp: '',
      language: {
        loadingRecords: '<i class="fa fa-spinner fa-pulse fa-3x fa-fw"></i><span class="sr-only">Loading...</span>'
      },
      rowId: 'id',
      deferRender: true,
      createdRow: function (row, data, dataIndex) {
        if (data.status === "maintenance") {
          $(row).attr('data-task', data.last_task_id);
        }
      },
      columns: [
        {
          title: 'Id',
          data: 'id',
          "render": function ( data, type, full, meta ) {
            if (type === 'display' || type === 'filter') {
              return '<a href="/isard-admin/admin/domains/render/Storage?searchStorageId='+ data +'">'+ data +'</a>'
            }
            return data
          }
        },
        {
          title: 'Path',
          data: 'path'
        },
        {
          title: 'Status',
          data: 'status',
          filter: true
        },
        {
          data: null, className: 'actions-control',
          orderable: false, width: '65px',
          render: function (data, type, row, meta) {
            buttons = `<button type="button" data-id="${row.id}" data-path="${row.path}" class="btn btn-pill-right btn-danger btn-xs btn-uuid-delete" title="Delete disk"><i class="fa fa-times"></i></button>`
            if (["duplicated"].includes(row.status)) {
              buttons += `<button type="button" data-id="${row.id}" data-path="${row.path}" class="btn btn-pill-right btn-info btn-xs btn-uuid-set-path" title="Set as storage path"><i class="fa fa-hdd-o"></i></button>`
            }
            return buttons;
          }
        },
      ],
    });
  })

  var selectedCategories = [$('meta[id=user_data]').attr('data-categoryid')]

  $("#btn-search").on("click", function () {
    var tables = [storage_ready, storagesMaintenance, storagesOtherTable].filter(Boolean);
    tables.forEach(table => {
      // do for each item filter box
      $("#filter-boxes .filter-item").each(function () {
        var operator = $(this).find(".operator-select").val();
        var title = $(this).find(".filter-box").attr("index");
        if ($(this)
          .find(".filter-box").val() == null) {
          var values = [""]
        } else {
          var values = $(this).find(".filter-box").val().map(value => `^${value.trim()}$`);
        }
        var searchParams = values.join("|");
        if (title === "category") {
          if (JSON.stringify(selectedCategories) !== JSON.stringify(values)) {
            selectedCategories = $(".filter-item #" + title).val();
            table.ajax.reload();
          }
        } else {
          // search in the loaded table content
          table.columns().every(function () {
            header = $(this.header()).text().trim().toLowerCase();
            if (header === title) {
              if (searchParams.length) {
                if (operator === "is") {
                  const regex = searchParams ?
                    '(?:' + searchParams + ')' : '';
                  this.search(regex, true, false).draw();
                } else if (operator === "is-not" && values.length) {
                  const regex = "^(?!.*?(" + searchParams + ")).*$"
                  this.search(regex, true, false).draw();
                }
              } else {
                this.search("", false, false).draw()
              }
            }
          });
        }
      });
      if (!$("#filter-category").length && selectedCategories !== null) {
        $('#category').empty();
        selectedCategories = null;
        table.ajax.reload();
      }

    });
  });

  $("#btn-reload").on("click", function () {
    reloadOtherFiltersContent(domains_table);
  });

  $("#btn-clear").on("click", function () {
    $('.filter-box').each(function () {
      removeFilter($(this).attr('id'))
    })
  });

  $('#filter-boxes').on('click', '.btn-delete-filter', function () {
    var name = $(this).prop('name');
    removeFilter(name);
  });

  $('#filter-select').on('change', function () {
    const item = $(this).val();
    if (item !== "null" && !$(`#filter-boxes #${item}`).length) {
      const node = newFilterBox(item);
      $('#filter-boxes').append(node);
      populateSelect(item);
      $(this).find(`option[value='${item}']`).remove();
    }
  });

  // WS
  $.getScript("/isard-admin/static/admin/js/socketio.js", socketio_on)
})

// FUNCTIONS

//// TABLE BUTTON EVENTS
$(document).on('click', '.btn-task-info', function () {
  var element = $(this);
  var task = element.data("task");
  element.html('<i class="fa fa-spinner fa-pulse"></i>')
  $.ajax({
    type: 'GET',
    url: '/api/v4/task/' + task,
    contentType: 'application/json',
    success: function (result) {
      element.html('<i class="fa fa-tasks"></i>')
      new PNotify({
        title: 'Last task info',
        text: '<pre><li><b>TASK ID</b>: ' + escapeHtmlText(result.id) + '</li><li><b>TASK</b>: ' + escapeHtmlText(result.task) + '</li><li><b>USER ID</b>: ' + escapeHtmlText(result.user_id) + '</li><li><b>TASK STATUS</b>: ' + escapeHtmlText(result.status) + '</li><li><b>RESULT</b>: ' + escapeHtmlText(JSON.stringify(result.result, undefined, 2)) + '</li></pre>',
        text_escape: false,
        hide: false,
        icon: '',
        opacity: 1,
        type: 'info',
        addclass: 'pnotify-center-large',
        confirm: {
          confirm: result.status === "failed",
          buttons: [
            {
              text: "Retry", click: function (notice) {
                retryFailedTask(result.id);
                notice.remove();
              }
            },
            { text: "Hide", click: function (notice) { notice.remove(); } }
          ]
        },
      })
    },
    error: function (xhr, ajaxOptions, thrownError) {
      element.html('<i class="fa fa-tasks" style="color:red" title="Task not found!"></i>')
      new PNotify({
        title: 'Error',
        text: xhr.responseJSON.description,
        hide: true,
        delay: 3000,
        icon: 'fa fa-warning',
        opacity: 1,
        type: 'error'
      });
    }
  });
})

// $(document).on('click', '.btn-check-qemu-img-info', function () {
//   element = $(this);
//   var id = element.data("id");
//   element.html('<i class="fa fa-spinner fa-pulse"></i>')
//   $.ajax({
//     type: 'PUT',
//     url: '/api/v4/item/storage/' + id + '/check_backing_chain',
//     contentType: 'application/json',
//     success: function (result) {
//       element.html('<i class="fa fa-refresh"></i>')
//       new PNotify({
//         title: 'Updated',
//         text: 'Storage backing chain succesfully',
//         hide: true,
//         delay: 2000,
//         icon: '',
//         opacity: 1,
//         type: 'success'
//       })
//     },
//     error: function (xhr, ajaxOptions, thrownError) {
//       element.html('<i class="fa fa-refresh" style="color:red" title="Error checking backing chain!"></i>')
//       new PNotify({
//         title: 'Error',
//         text: xhr.responseJSON.description,
//         hide: true,
//         delay: 3000,
//         icon: 'fa fa-warning',
//         opacity: 1,
//         type: 'error'
//       });
//     }
//   });
// });

$(document).on('click', '.btn-delete-scheduler', function () {
  element = $(this);
  var id = element.data("id");
  new PNotify({
    title: 'Confirmation Needed',
    text: "Are you sure you want to delete the scheduler associated with this storage, if any?",
    hide: false,
    opacity: 0.9,
    confirm: {
      confirm: true
    },
    buttons: {
      closer: false,
      sticker: false
    },
    history: {
      history: false
    },
    addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'DELETE',
      url: `/scheduler/${id}.stg_action`,
      contentType: 'application/json',
      success: function (result) {
        new PNotify({
          title: 'Deleted',
          text: 'Job deleted',
          hide: true,
          delay: 2000,
          icon: '',
          opacity: 1,
          type: 'success'
        })
      },
      error: function (data) {
        new PNotify({
          title: 'ERROR deleting scheduler',
          text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
          hide: true,
          delay: 3000,
          icon: 'fa fa-warning',
          opacity: 1,
          type: 'error'
        });
      }
    });
  });
});

$(document).on('click', '.btn-find', function () {
  element = $(this);
  var id = element.data("id");
  $.ajax({
    type: 'GET',
    url: '/api/v4/item/storage/' + id + '/find',
    contentType: 'application/json',
    success: function (result) {
      // The endpoint only enqueues the find task — the asynchronous
      // chain handler updates the storage status (ready / deleted)
      // when the scan actually completes. Saying "Storage found" here
      // misleads operators when the file is genuinely gone.
      new PNotify({
        title: 'Find task started',
        text: 'Status will update when the scan completes',
        hide: true,
        delay: 2000,
        icon: '',
        opacity: 1,
        type: 'success'
      })
    },
    error: function (xhr, ajaxOptions, thrownError) {
      new PNotify({
        title: 'Error',
        text: xhr.responseJSON.description,
        hide: true,
        delay: 3000,
        icon: 'fa fa-warning',
        opacity: 1,
        type: 'error'
      });
    }
  });
});

$(document).on('click', '.btn-retry-task', function () {
  element = $(this);
  var task = element.data("task");
  retryFailedTask(task);
})

$(document).on('click', '.btn-delete-orphan', function () {
  id = $(this).data("id");
  new PNotify({
    title: 'Confirmation Needed',
    text: "Are you sure you want to delete this orphan storage?",
    hide: false,
    opacity: 0.9,
    confirm: {
      confirm: true
    },
    buttons: {
      closer: false,
      sticker: false
    },
    history: {
      history: false
    },
    addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'DELETE',
      url: `/api/v4/item/storage/${id}`,
      contentType: 'application/json',
      success: function (result) {
        new PNotify({
          title: 'Deleted',
          text: 'Orphan storage deleted',
          hide: true,
          delay: 2000,
          icon: '',
          opacity: 1,
          type: 'success'
        })
        if (storagesMaintenance) {
          storagesMaintenance.ajax.reload();
        }
        if (storagesOtherTable) {
          storagesOtherTable.ajax.reload();
        }
      },
      error: function (xhr, ajaxOptions, thrownError) {
        new PNotify({
          title: 'ERROR',
          text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong',
          hide: true,
          delay: 3000,
          icon: 'fa fa-warning',
          opacity: 1,
          type: 'error'
        });
      }
    });
  }
  );

})

function retryFailedTask(taskId) {
    $.ajax({
    type: 'PUT',
    url: `/api/v4/admin/task/${taskId}/retry`,
    contentType: 'application/json',
    success: function (result) {
    new PNotify({
        title: 'Task retried',
        text: `Task ${taskId} retried`,
        hide: true,
        delay: 2000,
        icon: '',
        opacity: 1,
        type: 'success'
      })
    },
    error: function (xhr, ajaxOptions, thrownError) {
      new PNotify({
        title: 'Error',
        text: xhr.responseJSON?.description ? xhr.responseJSON.description : 'Something went wrong',
        hide: true,
        delay: 3000,
        icon: 'fa fa-warning',
        opacity: 1,
        type: 'error'
      });
    }
  });
}



$(document).on('click', '.btn-convert', function () {
  element = $(this);
  var storageId = element.data("id");
  $.ajax({
    url: `/api/v4/item/storage/${storageId}/has-derivatives`,
    type: 'GET',
    contentType: "application/json",
  }).done(function (data) {
    if (data.derivatives > 0) {
      new PNotify({
        title: `ERROR`,
        text: "This storage has derivatives",
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    } else {
      populateDiskFormatSelects(element.data("current_type"));
      modal = "#modalConvertStorage";
      $(modal + " select").empty();
      $(modal + " #id").val(storageId);
      populatePrioritySelect(modal);
      $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
    }
  });
});


$("#modalConvertStorage #send").on("click", function () {
  var form = $('#modalConvertStorageForm');
  form.parsley().validate();
  if (form.parsley().isValid()) {
    formData = form.serializeObject();

    body = {
      new_storage_type: formData.new_storage_type,
      priority: formData.priority ? formData.priority : "low",
      compress: formData["compress-cb"] === "on"
    }
    if (formData["change_status-cb"] === "on") {
      body.new_storage_status = formData["new_status"];
    }

    $.ajax({
      url: `/api/v4/item/storage/${formData.storage_id}/convert`,
      type: 'POST',
      data: JSON.stringify(body),
      contentType: 'application/json'
    }).done(function () {
      new PNotify({
        title: 'Task created successfully',
        text: `Performing convert on storage...`,
        hide: true,
        delay: 2000,
        opacity: 1,
        type: 'success'
      });
      $('.modal').modal('hide')
    }).fail(function (data) {
      new PNotify({
        title: `ERROR trying to convert storage`,
        text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    });

  }
});


// UUID validation helper for storage
function isValidStorageUUID(str) {
  var uuidRegex = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  return uuidRegex.test(str);
}

function initStorageSearchModal() {
  var modal = "#modalSearchStorage";
  $(modal + " #storage-info").hide();
  $(modal + " #storage-actions").hide();
  $(modal + "Form")[0].reset();

  $(modal + " #search-storage-btn")
    .off("click")
    .on("click", function () {
      var storageId = $(modal + " #storage-id").val().trim();
      if (!storageId) {
        new PNotify({
          title: "Error",
          text: "Please enter a storage ID to search for.",
          type: "error",
          hide: true,
          delay: 3000,
          icon: "fa fa-warning",
          opacity: 1,
        });
        return;
      }

      // Validate UUID format
      if (!isValidStorageUUID(storageId)) {
        new PNotify({
          title: "Invalid UUID",
          text: "Please enter a valid UUID format (e.g., xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx).",
          type: "error",
          hide: true,
          delay: 3000,
          icon: "fa fa-warning",
          opacity: 1,
        });
        return;
      }

      $.ajax({
        url: "/api/v4/admin/item/storage/search-info/" + storageId,
        type: "GET",
        contentType: "application/json",
      })
        .done(function (data) {
          function copyBtn(text) {
            if (!text || text === '-') return '';
            var escaped = escapeHtmlText(text);
            return ' <span class="copy-btn" data-copy="' + escaped + '" title="Copy to clipboard"><i class="fa fa-copy"></i></span>';
          }
          const storageFields = [
            { label: 'ID', value: data.id || '-', selector: '#storage-info-id' },
            { label: 'Status', value: data.status || '-', selector: '#storage-info-status' },
            { label: 'Path', value: (data.directory_path && data.id && data.type) ? `${data.directory_path}/${data.id}.${data.type}` : '-', selector: '#storage-info-path' },
            // Sub-GiB disks (load-test fixtures, freshly-created empty
            // disks, etc.) would render as "0.00 GB" / "0.02 GB" with a
            // fixed GB unit and read as "0" to operators. Pick the unit
            // dynamically (B / KiB / MiB / GiB) so the number is always
            // meaningful at a glance. Guard against 0 explicitly so the
            // `value ? ... : '-'` truthy-check above doesn't swallow it.
            { label: 'Size', value: (data.virtual_size === undefined || data.virtual_size === null) ? '-' : humanizeBytes(data.virtual_size), selector: '#storage-info-size' }
          ];
          storageFields.forEach(field => {
            const html = `${escapeHtmlText(field.value)}${copyBtn(field.value)}`;
            $(modal + ' ' + field.selector).html(html);
          });

          if (data.owner_data) {
            const ownerFields = [
              { selector: '#storage-info-user', name: data.owner_data.username || '-', id: data.user_id || '-' },
              { selector: '#storage-info-group', name: data.owner_data.group_name || '-', id: data.owner_data.group || '-' },
              { selector: '#storage-info-category', name: data.owner_data.category_name || '-', id: data.owner_data.category || '-' }
            ];
            ownerFields.forEach(field => {
              let html = `<b>Name: </b>${escapeHtmlText(field.name)}${copyBtn(field.name)}<br><b>ID: </b>${escapeHtmlText(field.id)}${copyBtn(field.id)}`;
              $(modal + ' ' + field.selector).html(html);
            });
          } else {
            $(modal + ' #storage-info-category').text('-');
            $(modal + ' #storage-info-group').text('-');
            $(modal + ' #storage-info-user').html('<i>The user does not exist</i>');
          }
          if (data.domains.length > 0) {
            let domainsHtml = '';
            data.domains.forEach(function (domain, id) {
              var escapedId = escapeHtmlText(domain.id);
              var escapedName = escapeHtmlText(domain.name);
              var escapedKind = escapeHtmlText(domain.kind);
              domainsHtml += `<div style="margin-bottom:6px;">
                <b>ID:</b> <span class="domain-id">${escapedId}</span>
                <span class="copy-btn" data-copy="${escapedId}" title="Copy ID to clipboard"><i class="fa fa-copy"></i></span><br>
                <b>Name:</b> <span class="domain-name">${escapedName}</span>
                <span class="copy-btn" data-copy="${escapedName}" title="Copy Name to clipboard"><i class="fa fa-copy"></i></span><br>
                <b>Kind:</b> <span class="domain-kind">${escapedKind}</span>
                <span class="copy-btn" data-copy="${escapedKind}" title="Copy Kind to clipboard"><i class="fa fa-copy"></i></span>
              </div>`;
            });
            $(modal + " #storage-info-domains").html(domainsHtml);
          } else {
            $(modal + " #storage-info-domains").html('-');
          }
          $(modal + " #storage-info").show();

          // Show actions panel and populate button data-ids. Set the
          // jQuery data cache too: the action handlers read $(this).data("id"),
          // which caches the value on first access — .attr() alone leaves it
          // stale, so every storage opened after the first kept the first id.
          $(modal + " #storage-actions").show();
          $(modal + " #storage-action-buttons button").attr("data-id", data.id).data("id", data.id);

          // Show admin-only actions if user is admin
          if ($("#user_data").data("role") === "admin") {
            $(modal + " .admin-only-actions").show();
          } else {
            $(modal + " .admin-only-actions").hide();
          }

          $(modal + " #storage-action-buttons button").each(function () {
            $(this).prop("disabled", !storageModalButtonAllowed(data, this.className));
          });
        })
        .fail(function (xhr) {
          var storageId = $(modal + " #storage-id").val().trim();
          var msg;
          if (xhr.status === 404) {
            msg = "Storage with UUID '" + storageId + "' not found.";
          } else if (xhr.responseJSON && xhr.responseJSON.description) {
            msg = xhr.responseJSON.description;
          } else {
            msg = "An error occurred while searching for the storage.";
          }
          new PNotify({
            title: "Error",
            text: msg,
            type: "error",
            hide: true,
            delay: 3000,
            icon: "fa fa-warning",
            opacity: 1,
          });
          $(modal + " #storage-info").hide();
          $(modal + " #storage-actions").hide();
        });
    });

  $(modal).modal({ backdrop: "static", keyboard: false }).modal("show");
}

function openStorageSearchModal(storageId) {
  initStorageSearchModal();
  if (storageId) {
    setTimeout(function() {
      $("#modalSearchStorage #storage-id").val(storageId);
      $("#modalSearchStorage #search-storage-btn").click();
    }, 100);
  }
}

$("#modalSearchStorage").off('click', '.copy-btn').on('click', '.copy-btn', function() {
    var text = $(this).data('copy');
    navigator.clipboard.writeText(text).then(() => {
        var icon = $(this).find('i');
        icon.removeClass('fa-copy').addClass('fa-check');
        setTimeout(function() {
            icon.removeClass('fa-check').addClass('fa-copy');
        }, 1500);
    }).catch(() => {
        new PNotify({ title: 'ERROR', text: 'Failed to copy to clipboard.', type: 'error', delay: 2000 });
    });
});

// Modal action buttons - trigger existing handlers
$(document).on("click", ".btn-modal-move", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("move", storageId);
});

$(document).on("click", ".btn-modal-virt_win_reg", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("virt_win_reg", storageId);
});

$(document).on("click", ".btn-modal-increase", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("increase", storageId);
});

$(document).on("click", ".btn-modal-create", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("create", storageId);
});

$(document).on("click", ".btn-modal-sparsify", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("sparsify", storageId);
});

$(document).on("click", ".btn-modal-dig-holes", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("dig-holes-now", storageId);
});

$(document).on("click", ".btn-modal-disconnect", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  triggerStorageAction("disconnect", storageId);
});

$(document).on("click", ".btn-modal-find", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  // Find action is a direct API call. The endpoint only enqueues the
  // task — see the .btn-find handler above for why this toaster cannot
  // honestly say "Storage found".
  $.ajax({
    type: 'GET',
    url: '/api/v4/item/storage/' + storageId + '/find',
    contentType: 'application/json',
    success: function (result) {
      new PNotify({
        title: 'Find task started',
        text: 'Status will update when the scan completes',
        hide: true,
        delay: 2000,
        icon: '',
        opacity: 1,
        type: 'success'
      });
    },
    error: function (xhr) {
      new PNotify({
        title: 'Error',
        text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong',
        hide: true,
        delay: 3000,
        icon: 'fa fa-warning',
        opacity: 1,
        type: 'error'
      });
    }
  });
});

$(document).on("click", ".btn-modal-delete", function() {
  var storageId = $(this).data("id");
  $("#modalSearchStorage").modal("hide");
  // Delete action with confirmation dialog
  new PNotify({
    title: 'Confirmation Needed',
    text: "Are you sure you want to delete storage " + storageId + "?",
    hide: false,
    opacity: 0.9,
    confirm: {
      confirm: true
    },
    buttons: {
      closer: false,
      sticker: false
    },
    history: {
      history: false
    },
    addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'DELETE',
      url: '/api/v4/item/storage/' + storageId,
      contentType: 'application/json',
      success: function (result) {
        new PNotify({
          title: 'Deleted',
          text: 'Storage deleted',
          hide: true,
          delay: 2000,
          icon: '',
          opacity: 1,
          type: 'success'
        });
        if (storage_ready) {
          storage_ready.ajax.reload();
        }
        if (storagesMaintenance) {
          storagesMaintenance.ajax.reload();
        }
        if (storagesOtherTable) {
          storagesOtherTable.ajax.reload();
        }
      },
      error: function (xhr) {
        new PNotify({
          title: 'ERROR deleting storage',
          text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong',
          hide: true,
          delay: 3000,
          icon: 'fa fa-warning',
          opacity: 1,
          type: 'error'
        });
      }
    });
  });
});

function triggerStorageAction(action, storageId) {
  // Create a temporary element to trigger existing handlers
  var tempBtn = $('<button class="btn-' + action + '" data-id="' + storageId + '"></button>');
  $("body").append(tempBtn);
  tempBtn.click();
  tempBtn.remove();
}

// UUID search box handler
$("#storage-uuid-search-btn").on("click", function() {
  var uuid = $("#storage-uuid-search").val().trim();
  if (uuid && !isValidStorageUUID(uuid)) {
    new PNotify({
      title: "Invalid UUID",
      text: "Please enter a valid UUID format.",
      type: "error",
      hide: true,
      delay: 3000,
      icon: "fa fa-warning",
      opacity: 1,
    });
    return;
  }
  initStorageSearchModal();
  if (uuid) {
    setTimeout(function() {
      $("#modalSearchStorage #storage-id").val(uuid);
      $("#modalSearchStorage #search-storage-btn").click();
    }, 100);
  }
});

// Allow Enter key to trigger search
$("#storage-uuid-search").on("keypress", function(e) {
  if (e.which === 13) {
    $("#storage-uuid-search-btn").click();
  }
});

$(document).on('click', '.btn-add-storage', function () {
  var modal = "#modalCreateStorage";
  $(modal + " #storage_id").val(null);
  $(modal + " #id").attr("disabled", true);
  $(modal + " #storage_id-wrapper").hide();
  $(modal + " #storage_pool").attr("disabled", false).empty();
  $(modal + " #owner-wrapper").show();
  // The owner is only required on the path that asks for one. Derive mode
  // hides the field and takes the owner from the parent disk, and parsley
  // validates display:none fields all the same, so the attribute has to
  // follow the mode. destroy() forces parsley to re-read it on the next
  // validate instead of reusing the constraints it bound on first use.
  $(modal + " #user").attr("required", "required");
  $(modal + "Form").parsley().destroy();
  $(modal + " .modal-body h4").text("Add new unattached storage disk");

  resetCreateDiskForm();

  $(modal + " #user").select2({
    placeholder: "Type at least 2 letters to search.",
    minimumInputLength: 2,
    dropdownParent: $(modal),
    ajax: {
      type: "POST",
      url: '/api/v4/items/alloweds/term/users',
      dataType: 'json',
      contentType: "application/json",
      delay: 250,
      data: function (params) {
        return JSON.stringify({
          term: params.term,
          pluck: ['id', 'name']
        });
      },
      processResults: function (data) {
        return {
          results: $.map(data, function (item, i) {
            return {
              text: item.name + '[' + item['uid'] + '] ',
              id: item.id
            }
          })
        };
      }
    },
  });

  $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
});


$(document).on('click', '.btn-create', function () {
  element = $(this);
  var id = element.data("id");
  var modal = "#modalCreateStorage";
  resetCreateDiskForm();

  $.ajax({
    url: `/api/v4/admin/item/storage/info/${id}`,
    type: 'GET',
    contentType: "application/json",
  }).done(function (data) {
    $.ajax({
      url: `/api/v4/storage-pool/by-path`,
      type: 'PUT',
      data: JSON.stringify({ "path": data["directory_path"] }),
      contentType: "application/json",
    }).done(function (pool) {
      var subpath = data["directory_path"].split(pool.mountpoint + "/")[1];
      $.each(pool.paths, function (key, value) {
        $.each(value, function (_, value) {
          if (subpath.endsWith(value.path)) {
            $(modal + " #kind").val(key);
          }
        });
      });
      if ($(modal + " #kind").val() != "template") {
        new PNotify({
          title: `ERROR`,
          text: 'Disks can only be derived from template disks',
          type: 'error',
          hide: true,
          icon: 'fa fa-warning',
          delay: 5000,
          opacity: 1
        });
      } else {
        $(modal + " #id").attr("disabled", false).val(id);
        $(modal + " .modal-body h4").text("Create derived storage disk");
        $(modal + " #storage_id-wrapper").show();
        $(modal + " #owner-wrapper").hide();
        $(modal + " #user").removeAttr("required");
        $(modal + "Form").parsley().destroy();
        $(modal + " #storage_pool").attr("disabled", true);
        $(modal + " #storage_id").text(id);
        $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
      }
    });
  });

});


$("#modalCreateStorage #send").on("click", function () {
  var form = $('#modalCreateStorageForm');
  form.parsley().validate();
  if (form.parsley().isValid()) {
    formData = form.serializeObject();
    unit = formData.size_unit != undefined ? formData.size_unit : "G";
    formData.size = formData.size + unit;
    var priority = $("#user_data").data("role") == "admin" ? formData.priority : "low";
    formData.storage_type = "qcow2";
    formData.usage = formData.usage_type;
    formData.parent = formData.parent || "";
    delete formData.size_unit;
    if (formData.parent) {
      performStorageOperation(formData, formData.parent, "create", "/api/v4/item/storage/priority/" + priority);
    } else {
      $.ajax({
        url: "/api/v4/item/storage/priority/" + priority,
        type: 'POST',
        data: JSON.stringify(formData),
        contentType: 'application/json',
      }).done(function () {
        new PNotify({
          title: 'Task created successfully',
          text: `Creating storage...`,
          hide: true,
          delay: 2000,
          opacity: 1,
          type: 'success'
        });
        $('.modal').modal('hide');
      }).fail(function (data) {
        new PNotify({
          title: "ERROR trying to create new storage",
          text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
          type: 'error',
          hide: true,
          icon: 'fa fa-warning',
          delay: 5000,
          opacity: 1
        });
      });
    }
  }
});


$(document).on('click', '.btn-virt_win_reg', function () {
  element = $(this);
  var storageId = element.data("id");
  modal = "#modalVirtWinReg";
  $.ajax({
    url: `/api/v4/item/storage/${storageId}/has-derivatives`,
    type: 'GET',
    contentType: "application/json",
  }).done(function (data) {
    if (data.derivatives > 0) {
      new PNotify({
        title: `ERROR`,
        text: "This storage has derivatives",
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    } else {
      $(modal + " #registry_file").prop("value", "")
      $(modal + " #id").val(storageId);
      populatePrioritySelect(modal);
      $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
    }
  }).fail(function (data) {
    new PNotify({
      title: `ERROR trying to edit Windows registry`,
      text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
      type: 'error',
      hide: true,
      icon: 'fa fa-warning',
      delay: 5000,
      opacity: 1
    });

  });
});


$("#modalVirtWinReg #send").on("click", function () {
  var form = $('#modalVirtWinRegForm');
  form.parsley().validate();
  if (form.parsley().isValid()) {
    data = form.serializeObject();
    var file = $('#registry_file')[0].files[0];
    if (file.type !== "text/x-ms-regedit") {
      new PNotify({
        title: `ERROR uploading file`,
        text: 'File must be a regedit file',
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    } else if (file.size > 1 * 1024 * 1024) { //1MB
      new PNotify({
        title: `ERROR uploading file`,
        text: 'File size must be less than 1MB',
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    } else {
      filecontents = "";
      var reader = new FileReader();
      reader.onload = function (event) {
        var fileContents = event.target.result;
        data["registry_patch"] = fileContents;
        var priority = $("#user_data").data("role") == "admin" ? data.priority : "low";
        var url = "/api/v4/item/storage/" + data["storage_id"] + "/virt-win-reg/priority/" + priority;
        performStorageOperation(data, data["storage_id"], "virt_win_reg", url);
      }
      reader.readAsText(file, 'UTF-8');
    }
  }
});


$(document).on('click', '.btn-sparsify', function () {
  element = $(this);
  var storageId = element.data("id");
  modal = "#modalSparsify";
  $.ajax({
    url: `/api/v4/item/storage/${storageId}/has-derivatives`,
    type: 'GET',
    contentType: "application/json",
  }).done(function (data) {
    if (data.derivatives > 0) {
      new PNotify({
        title: `ERROR`,
        text: "This storage has derivatives",
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
      return;
    }
    $(modal + " #id").val(storageId);
    populatePrioritySelect(modal);
    $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
  }).fail(function (data) {
    new PNotify({
      title: `ERROR trying to sparsify the disk`,
      text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
      type: 'error',
      hide: true,
      icon: 'fa fa-warning',
      delay: 5000,
      opacity: 1
    });

  });
});


$("#modalSparsify #send").on("click", function () {
  var form = $('#modalSparsifyForm');
  form.parsley().validate();
  if (form.parsley().isValid()) {
    data = form.serializeObject();
    var priority = $("#user_data").data("role") == "admin" ? data.priority : "low";
    var retry = $("#user_data").data("role") == "admin" ? data.retry : "0";
    var url = `/api/v4/item/storage/${data["storage_id"]}/sparsify/priority/${priority}`;
    performStorageOperation(data, data["storage_id"], "sparsify", url);
  }
});


// repair a damaged/leaky disk with `qemu-img check -r <what>`; the desktop must
// be stopped (the API refuses with 428 otherwise)
function repairStorage(storageId, what) {
  new PNotify({
    title: 'Confirmation Needed',
    text: `Repair storage ${storageId} with 'qemu-img check -r ${what}'? Its desktop must be stopped.`,
    hide: false,
    opacity: 0.9,
    type: 'error',
    confirm: { confirm: true },
    buttons: { closer: false, sticker: false },
    history: { history: false },
    addclass: 'pnotify-center-large',
    width: '550'
  }).get().on('pnotify.confirm', function () {
    document.body.classList.add('loading-cursor');
    var notify = new PNotify();
    $.ajax({
      type: 'PUT',
      url: `/api/v4/item/storage/${storageId}/repair/${what}`,
      contentType: 'application/json',
      success: function () {
        document.body.classList.remove('loading-cursor');
        notify.update({
          title: 'Repair queued',
          text: `Queued repair (${what}) on ${storageId}. The row will refresh as it progresses.`,
          type: 'success', hide: true, delay: 4000, icon: 'fa fa-success', opacity: 1
        });
        if (storagesOtherTable) storagesOtherTable.ajax.reload(null, false);
      },
      error: function (xhr) {
        document.body.classList.remove('loading-cursor');
        notify.update({
          title: 'ERROR repairing storage',
          text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong',
          type: 'error', hide: true, delay: 5000, icon: 'fa fa-alert-sign', opacity: 1
        });
      }
    });
  });
}

$(document).on('click', '.btn-repair-leaks', function () {
  repairStorage($(this).data('id'), 'leaks');
});

$(document).on('click', '.btn-repair-all', function () {
  repairStorage($(this).data('id'), 'all');
});

// batch-repair every ready disk still carrying a repair_leaks mark (healthy but
// wasting space) through the pending-actions index
$(document).on('click', '#btn-repair-all-pending-leaks', function () {
  new PNotify({
    title: 'Confirmation Needed',
    text: "Repair ALL disks still carrying a 'repair_leaks' mark (qemu-img check -r leaks)? They are healthy but wasting space.",
    hide: false,
    opacity: 0.9,
    type: 'error',
    confirm: { confirm: true },
    buttons: { closer: false, sticker: false },
    history: { history: false },
    addclass: 'pnotify-center-large',
    width: '550'
  }).get().on('pnotify.confirm', function () {
    document.body.classList.add('loading-cursor');
    var notify = new PNotify();
    $.ajax({
      type: 'PUT',
      url: '/api/v4/items/storage/repair/leaks',
      contentType: 'application/json',
      success: function (data) {
        document.body.classList.remove('loading-cursor');
        const report = storageBatchReport(data);
        notify.update({
          title: 'Repair queued',
          text: report.text,
          text_escape: false,
          type: report.refused ? 'info' : 'success', hide: !report.refused, delay: 4000, opacity: 1
        });
        storage_ready.ajax.reload(null, false);
      },
      error: function (xhr) {
        document.body.classList.remove('loading-cursor');
        notify.update({
          title: 'ERROR repairing pending leaks',
          text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong',
          type: 'error', hide: true, delay: 5000, icon: 'fa fa-alert-sign', opacity: 1
        });
      }
    });
  });
});

// row action: check a disk's integrity (qemu-img check) outside a migration
$(document).on('click', '.btn-check-integrity', function () {
  const id = $(this).data('id');
  new PNotify({
    title: 'Confirmation Needed',
    text: `Run an integrity check (qemu-img check) on ${id}?`,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'PUT',
      url: `/api/v4/admin/item/storage/${id}/check`,
      contentType: 'application/json',
      success: function () {
        new PNotify({ title: 'Check queued', text: `Integrity check queued on ${id}.`, type: 'success', hide: true, delay: 2500, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR checking storage', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

// row action: count the zeros of a disk's file
$(document).on('click', '.btn-zero-scan-now', function () {
  const id = $(this).data('id');
  $.ajax({
    type: 'PUT',
    url: `/api/v4/admin/item/storage/${id}/zero-scan`,
    contentType: 'application/json',
    success: function () {
      new PNotify({ title: 'Zero scan queued', text: `Zero scan queued on ${id}.`, type: 'success', hide: true, delay: 2500, opacity: 1 });
    },
    error: function (xhr) {
      new PNotify({ title: 'ERROR scanning storage', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
    }
  });
});

function storageBulkCheckRequest (status) {
  return { type: 'PUT', url: `/api/v4/admin/items/storage/check/${encodeURIComponent(status)}` };
}

function storageBatchAccepted (what, data) {
  return storageNoticeHtml(`Queuing ${what} on ${data.accepted} ${data.status} disk(s) in the background. A notice will say how many were queued and why any was refused.`);
}

// A batch notice; the per-row notices other pages send (an id, or a delete) are not ours.
function storageAdminNotice (data) {
  const params = data.params || {};
  if (data.id || params.delete) return null;
  return {
    title: storageNoticeHtml(data.title),
    title_escape: false,
    text: storageNoticeHtml(data.description),
    text_escape: false,
    type: data.type,
    hide: params.hide !== false,
    delay: 6000,
    opacity: 1
  };
}

$(document).on('click', '#btn-check-integrity-status', function () {
  const status = $('#check-integrity-status').val();
  new PNotify({
    title: 'Confirmation Needed',
    text: `Run an integrity check (qemu-img check) on every ${escapeHtmlText(status)} disk? A disk a running desktop holds open is reported as refused, not silently skipped.`,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      ...storageBulkCheckRequest(status),
      contentType: 'application/json',
      success: function (data) {
        new PNotify({ title: 'Checks accepted', text: storageBatchAccepted('integrity checks', data), text_escape: false, type: 'info', hide: true, delay: 6000, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR checking storage', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

// row action: sparsify a disk now
$(document).on('click', '.btn-sparsify-now', function () {
  const id = $(this).data('id');
  new PNotify({
    title: 'Confirmation Needed',
    text: `Sparsify disk ${id}?`,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'PUT',
      url: `/api/v4/item/storage/${id}/sparsify/priority/default`,
      contentType: 'application/json',
      success: function () {
        new PNotify({ title: 'Sparsify queued', text: `Sparsify queued on ${id}.`, type: 'success', hide: true, delay: 2500, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR sparsifying storage', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

// row action: give back the zero blocks of a disk (fallocate --dig-holes)
$(document).on('click', '.btn-dig-holes-now', function () {
  const id = $(this).data('id');
  // a read-only disk may be a base other disks read: that one is changed on a copy
  const maybeBase = String($(this).data('maybe-base')) === '1';
  const how = maybeBase
    ? 'If other disks read it, a dug copy is made and verified beside it while they keep running, and it waits as swap_base until it is swapped in with every derived desktop stopped.'
    : 'Its content does not change; the disk and its desktop are in maintenance while it is dug.';
  new PNotify({
    title: 'Confirmation Needed',
    text: `Give back the zero blocks of disk ${escapeHtmlText(id)}? ${how}<br><label><input type="checkbox" class="dig-holes-verify"> Verify the content of an in-place dig (reads the disk twice, about 10 minutes per 100 GiB)</label>`,
    text_escape: false,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    const verify = $(this).find('.dig-holes-verify').is(':checked');
    $.ajax({
      type: 'PUT',
      url: `/api/v4/item/storage/${id}/dig-holes/priority/low?verify=${verify}`,
      contentType: 'application/json',
      success: function () {
        new PNotify({ title: 'Queued', text: `Giving back zero blocks of ${id}.`, type: 'success', hide: true, delay: 2500, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR giving back zero blocks', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

// What a swap of a prepared base copy answered: its task, or the desktops it stopped first.
function baseChangeApplyNotice (id, data) {
  if (data && data.stopping && data.stopping.length) {
    return `Stopping ${data.stopping.length} derived desktop(s) of ${id}; the copy is swapped in once they are stopped.`;
  }
  return `Swapping the prepared copy of ${id} in.`;
}

$(document).on('click', '.btn-base-change-apply', function () {
  const id = $(this).data('id');
  new PNotify({
    title: 'Confirmation Needed',
    text: `Swap the verified copy of ${escapeHtmlText(id)} in? Every derived disk and desktop is parked for the seconds it takes; it is refused while any derived desktop is running.<br><label><input type="checkbox" class="base-change-force"> Stop the running derived desktops first</label>`,
    text_escape: false,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    const force = $(this).find('.base-change-force').is(':checked');
    $.ajax({
      type: 'PUT',
      url: `/api/v4/item/storage/${id}/base-change/apply?force=${force}`,
      contentType: 'application/json',
      success: function (data) {
        new PNotify({ title: 'Queued', text: baseChangeApplyNotice(id, data), type: 'success', hide: true, delay: 4000, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR swapping the prepared copy', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 6000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

$(document).on('click', '.btn-base-change-discard', function () {
  const id = $(this).data('id');
  new PNotify({
    title: 'Confirmation Needed',
    text: `Discard the prepared copy of ${escapeHtmlText(id)}? The disk itself was never written.`,
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'DELETE',
      url: `/api/v4/item/storage/${id}/base-change`,
      success: function () {
        new PNotify({ title: 'Queued', text: `Discarding the prepared copy of ${id}.`, type: 'success', hide: true, delay: 2500, opacity: 1 });
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR discarding the prepared copy', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});

// batch: run one storage-sweep pass now with the enabled actions and the
// budget from the form (calls the same endpoint the nightly cron uses)
$(document).on('click', '#btn-run-sweep-now', function () {
  const maxDisks = parseInt($('#sweep-now-max-disks').val()) || 0;
  const maxGib = parseInt($('#sweep-now-max-gib').val()) || 0;
  new PNotify({
    title: 'Confirmation Needed',
    text: 'Run one storage sweep pass now, with the actions enabled in the sweep config?',
    hide: false, opacity: 0.9, confirm: { confirm: true },
    buttons: { closer: false, sticker: false }, addclass: 'pnotify-center-large'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'POST',
      url: '/api/v4/admin/storage/sweep/run',
      contentType: 'application/json',
      data: JSON.stringify({ max_disks: maxDisks, max_bytes: maxGib * 1024 * 1024 * 1024 }),
      success: function (r) {
        new PNotify({ title: 'Sweep pass done', text: `Sweep result: ${JSON.stringify(r.actions)}`, type: 'success', hide: true, delay: 4000, opacity: 1 });
        storage_ready.ajax.reload(null, false);
      },
      error: function (xhr) {
        new PNotify({ title: 'ERROR running sweep', text: xhr.responseJSON ? xhr.responseJSON.description : 'Something went wrong', type: 'error', hide: true, delay: 5000, opacity: 1 });
      }
    });
  }).on('pnotify.cancel', function () { });
});


$(document).on('click', '.btn-move', function () {
  element = $(this);
  var storageId = element.data("id");
  modal = "#modalMoveStorage";
  $(modal + " #id").val(storageId);
  resetMoveForm();
  populateSelectMethod(modal);
  populateSelectAfterRSync(modal);
  $.ajax({
    url: `/api/v4/item/storage/${storageId}/has-derivatives`,
    type: 'GET',
    contentType: "application/json",
  }).done(function (data) {
    if (data.derivatives > 0) {
      new PNotify({
        title: `ERROR`,
        text: "This storage has derivatives",
        type: 'error',
        hide: true,
        icon: 'fa fa-warning',
        delay: 5000,
        opacity: 1
      });
    } else {
      $.ajax({
        url: `/api/v4/admin/item/storage/info/${storageId}`,
        type: 'GET',
        contentType: "application/json",
      }).done(function (data) {
        $.ajax({
          url: `/api/v4/storage-pool/by-path`,
          type: 'PUT',
          data: JSON.stringify({ "path": data["directory_path"] }),
          contentType: "application/json",
        }).done(function (pool) {
          var subpath = data["directory_path"].split(pool.mountpoint + "/")[1];
          $.each(pool.paths, function (key, value) {
            $.each(value, function (_, value) {
              if (subpath.endsWith(value.path)) {
                $(modal + " #kind").val(key);
              }
            });
          });
          $(modal + " #storage_pool-name").empty().append(`<option selected value="${pool.id}">${pool.name}</option>`);
          populateSelectByPool(modal, pool, data, pool.is_default);
          // addSelectStoragePoolListeners(data);
          $.ajax({
            url: `/api/v4/storage-pools`,
            type: 'GET',
          }).done(function (data) {
            $(modal + " #storage_pool").append(`<option disabled>-- Select a destination storage pool --</option>`)
            $.each(data, function (key, value) {
              if (value.id != pool.id) {
                $(modal + " #storage_pool").append(`<option value="${value.id}">${value.name}</option>`);
              }
            })
          });
          $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
        });
      }).fail(function (data) {
        new PNotify({
          title: 'ERROR',
          text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
          type: 'error',
          hide: true,
          icon: 'fa fa-warning',
          delay: 5000,
          opacity: 1
        });
      });
    }
  });
});


$("#modalMoveStorage #send").on("click", function () {
  var form = $("#modalMoveStorageForm");
  form.parsley().validate();
  if (form.parsley().isValid()) {
    data = form.serializeObject();
    const type = data["pool-radio"] == "same_pool" ? "byPath" : "byStoragePool";
    data["storage_pool"] = $("#modalMoveStorage #storage_pool").val();
    delete data["pool-radio"];
    delete data["moving-tool"];
    performMoveOperation(data, type);
  }
});



$(document).on('click', '.btn-disconnect', function () {
  element = $(this);
  var storageId = element.data("id");
  
  modal = "#modalDisconnect";
  $(modal + " #id").val(storageId);
  
  populatePrioritySelect(modal);
  $(modal).modal({ backdrop: 'static', keyboard: false }).modal('show');
});


$("#modalDisconnect #send").on("click", function () {
  var form = $('#modalDisconnectForm');
  form.parsley().validate();
  if (form.parsley().isValid()) {
    data = form.serializeObject();
    var priority = $("#user_data").data("role") == "admin" ? data.priority : "low";
    var retry = $("#user_data").data("role") == "admin" ? data.retry : "0";
    var url = `/api/v4/item/storage/${data["storage_id"]}/disconnect/priority/${priority}`;
    performStorageOperation(data, data["storage_id"], "disconnect", url);
  }
});

function socketio_on() {
  socket.on('msg', function (rawData) {
    const notice = storageAdminNotice(JSON.parse(rawData));
    if (notice) new PNotify(notice);
  });
  socket.on('storage', function (rawData) {
    const data = JSON.parse(rawData);
    if (!data || !data.id) return;
    const id = '#' + data.id.replaceAll("/", "_");

    // Locate the row across the three tables. ``storage_ready`` and
    // ``storagesMaintenance`` are always loaded; ``storagesOtherTable``
    // is only present once the user picks a status from the dropdown.
    const tables = [storage_ready, storagesMaintenance];
    if (storagesOtherTable) tables.push(storagesOtherTable);
    let fromTable = null;
    for (const t of tables) {
      if (t && typeof t.row(id).id() !== 'undefined') {
        fromTable = t;
        break;
      }
    }

    // Data-only update (no status field in the event): refresh the row
    // in place if it's visible somewhere. Driven by the changefeed
    // ``StorageHandler`` when only data fields (e.g. ``qemu-img-info``,
    // ``storages_with_uuid``) changed.
    if (!("status" in data)) {
      if (fromTable) {
        const actual_data = fromTable.row(id).data();
        fromTable.row(id).data({ ...actual_data, ...data }).invalidate();
      }
      return;
    }

    // Status-changed update. Route to the target table:
    //   - ``ready``        → top table
    //   - ``maintenance``  → middle table
    //   - else             → bottom (Other status) table, but only if the
    //                        user has picked that status in the dropdown
    let toTable = null;
    if (data.status === 'ready') {
      toTable = storage_ready;
    } else if (data.status === 'maintenance') {
      toTable = storagesMaintenance;
    } else if (storagesOtherTable && otherTableStatus && otherTableStatus === data.status) {
      toTable = storagesOtherTable;
    }

    // Make sure the Other-status dropdown shows the new status's option
    // so admins can drill into it. ``ready`` / ``maintenance`` have
    // dedicated tables so they don't belong on this dropdown.
    if (data.status !== 'ready' && data.status !== 'maintenance') {
      if (!$("#status #" + data.status).length) {
        $('#status').append($('<option>', {
          value: data.status,
          id: data.status,
          text: `${data.status} (1 item)`
        }));
      }
    }

    if (fromTable) {
      const actual_data = fromTable.row(id).data();
      const status_changed = actual_data.status !== data.status;
      if (toTable === fromTable) {
        // Same table — update in place.
        fromTable.row(id).data({ ...actual_data, ...data }).invalidate();
      } else {
        fromTable.row(id).remove().draw();
        if (toTable) {
          toTable.row.add({ ...actual_data, ...data }).draw();
        }
      }
      if (status_changed) {
        showNotification(data.status);
      }
    } else if (toTable) {
      // Row not currently displayed; add it to the matching table.
      toTable.row.add(data).draw();
    }
  });
  socket.on('task', function (data) {
    var data = JSON.parse(data);
    var taskRow = $(`tr[data-task="${data.id}"]`);
    if (taskRow.length > 0) {
      // The row carrying ``data-task`` could be in any of the three
      // storage tables — pick the one that actually has it.
      const tables = [storage_ready, storagesMaintenance];
      if (storagesOtherTable) tables.push(storagesOtherTable);
      for (const t of tables) {
        if (!t || !t.selector) continue;
        var rowData = t.row(taskRow).data();
        if (rowData) {
          rowData.progress = data.progress;
          rowData.queue_position = data.effective_position;
          rowData.eta_seconds = data.eta_seconds;
          t.row(taskRow).data(rowData).draw();
          break;
        }
      }
    }
  });
}

function showNotification(status) {
  // Map the new status to the table the row was just moved to. Keep the
  // table names in sync with the three ``<table>`` ids in storage.html.
  const tableNames = {
    'ready': 'ready storage',
    'maintenance': 'maintenance',
  };
  const storageTable = tableNames[status] || 'other status';
  new PNotify({
    title: `Disk status changed to ${status}`,
    text: `Disk is now ${status} and moved to the ${storageTable} storage table`,
    hide: true,
    delay: 5000,
    icon: '',
    opacity: 1,
    type: 'warning'
  });
}

function format(rowData) {
  var childTable =
    '<table id="cl' +
    rowData.id.replaceAll("/", "_") +
    '" class="display compact nowrap w-100" width="100%">' +
    "</table>" +
    `<div id="ContainerStoragesWithUUID${rowData.id.replaceAll("/", "_")}">
      <span id="TitleStoragesWithUUID${rowData.id.replaceAll("/", "_")}">
        <b>Other storage files with the same UUID</b> (${rowData.id}):
      </span>
      <table id="StoragesWithUUID${rowData.id.replaceAll("/", "_")}" 
        class="display compact nowrap w-100" width="100%">
      </table>
    </div>`;
  return $(childTable).toArray();
}

function loadTableFilters(table) {
  // Create the table footer
  var tfoot = $('<tfoot><tr></tr><tr><th colspan="13" style="text-align:right" class="storagesOtherTableTotalSize"></th></tr></tfoot>').appendTo($(table.api().table().node()));

  // Add footer filters
  $(table.api().table().header()).find('th').each(function (index) {
    if (![0, 12, 13].includes(index)) { // Exclude specific columns like the checkbox, actions and task columns
      $('<th></th>')
        .appendTo(tfoot.find('tr:first'))
        .append($(`<input type="text" placeholder="Filter"/>`)
          .on('keyup change', function () {
            table.api().column(index).search($(this).val()).draw();
          })
        );
    } else {
      $('<th></th>').appendTo(tfoot.find('tr'));
    }
  });
}

function createDatatable(tableId, status, initCompleteFn = null, ajaxUrl = null) {
  return $(tableId).DataTable({
    ajax: ajaxUrl
      ? { url: ajaxUrl, contentType: 'application/json', type: 'GET' }
      : {
        url: `/api/v4/admin/items/storage/by-status/${status}`,
        contentType: 'application/json',
        type: 'POST',
        data: function () {
          var categories = [];
          categories = $('#filter-category #category').val();
          if ($('#filter-category').length && status == "ready") {
            return JSON.stringify({
              'categories': categories
            });
          }
          return JSON.stringify({});
        }
      },
    sAjaxDataProp: '',
    language: {
      loadingRecords: '<i class="fa fa-spinner fa-pulse fa-3x fa-fw"></i><span class="sr-only">Loading...</span>'
    },
    rowId: 'id',
    deferRender: true,
    createdRow: function (row, data, dataIndex) {
      if (data.status === "maintenance") {
        $(row).attr('data-task', data.last_task_id);
      }
    },
    columns: [
      {
        className: "details-control",
        orderable: false,
        data: null,
        defaultContent: '<button id="btn-details" class="btn btn-xs btn-info" type="button"  data-placement="top" ><i class="fa fa-plus"></i></button>',
      },
      {
        className: "info-control",
        orderable: false,
        data: null,
        width: '30px',
        render: function(data, type, row) {
          return '<button id="btn-info" class="btn btn-xs btn-info" type="button" data-id="' + row.id + '" title="Show storage info"><i class="fa fa-info-circle"></i></button>';
        }
      },
      {
        title: 'Status',
        data: 'status',
        filter: true,
        render: function (data, type, row, meta) {
          // a damaged disk carries WHY it is damaged; show it inline so the
          // admin can tell a repairable leak set from real corruption
          if (type === 'display' && data === 'damaged' && row.damage_reason) {
            return `${data} <span class="label label-danger" title="${row.damage_reason}">${row.damage_reason}</span>`;
          }
          return data;
        }
      },
      {
        title: 'Path',
        data: 'directory_path'
      },
      {
        title: 'Id',
        data: 'id'
      },
      {
        title: 'Format',
        data: 'type',
      },
      {
        title: 'Size',
        data: 'qemu-img-info.virtual-size',
        defaultContent: '-',
        render: function (data, type, row, meta) {
          if (!data) return '-';
          if (type === 'display' || type === 'filter') {
            return formatBytes(data);
          }
          return data;
        }
      },
      {
        title: 'Used',
        data: 'qemu-img-info.actual-size',
        defaultContent: '-',
        render: function (data, type, row, meta) {
          if (!data) return '-';
          if (type === 'display' || type === 'filter') {
            return formatBytes(data);
          }
          return data;
        }
      },
      {
        title: 'Parent',
        data: 'parent',
        defaultContent: '-'
      },
      {
        title: 'User',
        data: 'user_name',
        render: $.fn.dataTable.render.text()
      },
      {
        title: 'Category',
        data: 'category',
        render: $.fn.dataTable.render.text()
      },
      {
        title: 'Progress',
        data: 'progress',
        visible: status == "maintenance",
        render: function (data, type, row) {
          if (data != undefined || status != "maintenance") {
            return renderProgress(data) + renderQueueEstimate(row);
          } else { return '-' }
        }
      },
      {
        title: 'Domains',
        data: 'domains'
      },
      { data: "perms", title: "Perms" },
      {
        title: 'Pending',
        data: 'pending_actions',
        defaultContent: '-',
        orderable: false,
        render: function (data, type, row, meta) {
          if (!data || !Object.keys(data).length) return '-';
          return Object.keys(data)
            .map(a => `<span class="label label-warning" title="pending action">${a}</span>`)
            .join(' ');
        }
      },
      {
        title: 'Last status change',
        data: 'status_time',
        defaultContent: 'N/A',
        render: function (statusTime, type, full, meta) {
          if (!statusTime) return "N/A";
          if (type == "display" || type === 'filter') {
            return moment.unix(statusTime).fromNow();
          }
          return statusTime;
        }
      },
      {
        title: 'Task',
        // Served from the task index; the retired row scalar is gone.
        data: 'last_task_id',
        defaultContent: '-',
        visible: $('meta[id=user_data]').attr('data-role') === 'admin',
        render: function (data, type, row, meta) {
          if (data) {
            return '<button type="button" data-task="' + data + '" class="btn btn-pill-right btn-info btn-xs btn-task-info" title="Show last task info"><i class="fa fa-tasks"></i></button>'
          } else {
            '-'
          }
        }
            },
      {
        className: 'actions-control',
        orderable: false,
        data: null,
        width: '105px',
        visible: $('meta[id=user_data]').attr('data-role') === 'admin',
        render: function (data, type, row, meta) {
          return storageRowActions(row).join(' ');
        }
      }
    ],
    initComplete: function () {
      loadTableFilters(this);
      if (initCompleteFn) {
        initCompleteFn()
      }
    },
  });
}

function showRowDetails(table, tr, row) {
  if (row.child.isShown()) {
    row.child.hide();
    tr.removeClass('shown');
  } else {
    table.rows('.shown').every(function () {
      this.child.hide();
      $(this.node()).removeClass('shown');
    });

    row.child(format(row.data())).show();
    if ($("#user_data").data("role") == "admin") {
      $('#cl' + row.data().id).parent().prepend(detailButtons(row.data()));
    }

    childTable = $('#cl' + row.data().id).DataTable({
      dom: "t",
      ajax: {
        url: "/api/v4/item/storage/" + row.data().id + "/parents",
        contentType: "application/json",
        type: "GET",
      },
      sAjaxDataProp: "",
      language: {
        loadingRecords:
          '<i class="fa fa-spinner fa-pulse fa-3x fa-fw"></i><span class="sr-only">Loading...</span>',
      },
      columns: [
        { data: null, title: "#", render: function (data, type, full, meta) { return meta.row + 1; } },
        { data: "id", title: "storage id", render: function (data, type, full, meta) { if (meta.row == 0) { return '<b>' + data + '</b>' } else { return data } } },
        { data: "status", title: "storage status" },
        { data: "parent_id", title: "parent storage id" },
        {
          data: "domains", title: "domains",
          render: function (data, type, full, meta) {
            links = []
            $(data).each(function (index, value) {
              let kind = value.kind.charAt(0).toUpperCase() + value.kind.slice(1).replace(/_/g, ' ')
              links[index] = '<a href="/isard-admin/admin/domains/render/' + kind + 's?searchDomainId=' + encodeURIComponent(value.id) + '"><b>' + kind[0] + ': </b>' + escapeHtmlText(value.name) + '</a>'
            });
            return links.join(', ')
          }
        },
      ],
      columnDefs: [
      ],
      order: [],
      select: false,
    });

    StoragesWithUUIDTable = $('#StoragesWithUUID' + row.data().id).DataTable({
      dom: "t",
      ajax: {
        url: "/api/v4/item/storage/" + row.data().id + "/storages_with_uuid",
        contentType: "application/json",
        type: "GET",
      },
      sAjaxDataProp: "",
      language: {
        loadingRecords:
          '<i class="fa fa-spinner fa-pulse fa-3x fa-fw"></i><span class="sr-only">Loading...</span>',
      },
      columns: [
        { data: null, title: "#", render: function (data, type, full, meta) { return meta.row + 1; } },
        { data: "path", title: "Storage path" },
        { data: "status", title: "File status" },
        {
          data: null, className: 'actions-control',
          orderable: false, width: '0',
          render: function (data, type, full, meta) {
            buttons = `<button type="button" data-id="${row.data().id}" data-path="${full.path}" class="btn btn-pill-right btn-danger btn-xs btn-uuid-delete" title="Delete disk"><i class="fa fa-times"></i></button>`
            if (["duplicated"].includes(full.status)) {
              buttons += `<button type="button" data-id="${row.data().id}" data-path="${full.path}" class="btn btn-pill-right btn-info btn-xs btn-uuid-set-path" title="Set as storage path"><i class="fa fa-hdd-o"></i></button>`
            }
            return buttons;
          }
        }
      ],
      columnDefs: [
      ],
      order: [],
      select: false,
      fnInitComplete : function() {
        if ($(this).find('tbody tr').length<1) {
          $(`#ContainerStoragesWithUUID${row.data().id.replaceAll("/", "_")}`).hide();
        }
      }
    });
    tr.addClass('shown')
  }
}

$(document).on('click', '.btn-uuid-delete', function () {
  var element = $(this);
  var storage_id = element.data("id");
  var path = element.data("path");
  new PNotify({
    title: 'Confirmation Needed',
    text: "Are you sure you want to delete the disk " + path + "?",
    hide: false,
    opacity: 1,
    type: 'error',
    confirm: {
      confirm: true
    },
    buttons: {
      closer: false,
      sticker: false
    },
    history: {
      history: false
    },
    addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'DELETE',
      url: `/api/v4/item/storage/${storage_id}/path`,
      contentType: 'application/json',
      data: JSON.stringify({ "path": path }),
      success: function (result) {
        new PNotify({
          title: 'Deleted',
          text: 'Disk deleted',
          hide: true,
          delay: 2000,
          icon: '',
          opacity: 1,
          type: 'success'
        })
      },
      error: function (data) {
        new PNotify({
          title: 'ERROR deleting disk',
          text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
          hide: true,
          delay: 3000,
          icon: 'fa fa-warning',
          opacity: 1,
          type: 'error'
        });
      }
    });
  });
});

$(document).on('click', '.btn-uuid-set-path', function () {
  var element = $(this);
  var storage_id = element.data("id");
  var path = element.data("path");
  new PNotify({
    title: 'Confirmation Needed',
    text: `Are you sure you want set this storage's disk to ${path}?
    This might get changed if "find disk" is called again.`,
    hide: false,
    opacity: 1,
    type: 'info',
    confirm: {
      confirm: true
    },
    buttons: {
      closer: false,
      sticker: false
    },
    history: {
      history: false
    },
    addclass: 'pnotify-center'
  }).get().on('pnotify.confirm', function () {
    $.ajax({
      type: 'PUT',
      url: `/api/v4/item/storage/${storage_id}/path`,
      contentType: 'application/json',
      data: JSON.stringify({ "path": path }),
      success: function (result) {
        new PNotify({
          title: 'Path set',
          text: `Path for storage ${storage_id} set to ${path}`,
          hide: true,
          delay: 2000,
          icon: '',
          opacity: 1,
          type: 'success'
        })
      },
      error: function (data) {
        new PNotify({
          title: 'ERROR seting storage path',
          text: data.responseJSON ? data.responseJSON.description : 'Something went wrong',
          hide: true,
          delay: 3000,
          icon: 'fa fa-warning',
          opacity: 1,
          type: 'error'
        });
      }
    });
  });
});

function detailButtons(storage) {
  // Replaces the previous inline button cluster (Move / Increase /
  // Sparsify / etc.) with a single "Storage actions" button that opens
  // the existing #modalSearchStorage modal pre-populated for this row.
  // The modal already shows storage info and the same action buttons,
  // grouped by role — see storage_modals.html (#storage-action-buttons).
  if (storage.status != "ready") return "";
  return `<div class="col-md-12 col-sm-12 col-xs-12">
      <div class="x_panel" style="background-color: #F7F7F7;">
        <div class="row">
          <div class="col-md-12 col-sm-12 col-xs-12">
            <div class="x_content">
              <div class="row">
                <div class="col-md-12 col-sm-12 col-xs-12">
                  <div class="x_panel" style="margin:3px;">
                    <button class="btn btn-info btn-xs btn-storage-actions" data-id="${storage.id}" type="button"
                      data-placement="top" title="Open storage info and actions"><i class="fa fa-cogs m-right-xs"></i>
                      Storage actions
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>`;
}

// Single entry point for the per-row actions modal. Mirrors the
// btn-info handler but lives on the detail-row panel so admins don't
// have to scroll back up to the per-row info icon after expanding a
// chain.
$(document).on('click', '.btn-storage-actions', function () {
  openStorageSearchModal($(this).data('id'));
});

function populateDiskFormatSelects(currentType) {
  $("#current-disk_format").append(`<option selected disabled value="${currentType}">.${currentType}</option>`);

  $("#modalConvertStorageForm #new-disk_format").append(`
    <option value="qcow2">.qcow2</option>
    <option value="vmdk">.vmdk</option>
  `);
  $(`#modalConvertStorageForm #new-disk_format option[value="${currentType}"]`).remove();

  $("#modalConvertStorageForm #new-status").append(`
    <option value="ready">Ready</option>
    <option value="downloadable">Downloadable</option>
  `);

}

function addCheckboxListeners() {
  $("#modalConvertStorageForm #change_status-cb").on('ifChecked', function (event) {
    $("#modalConvertStorageForm #new_status-content").show();
  });
  $("#modalConvertStorageForm #change_status-cb").on('ifUnchecked', function (event) {
    $("#modalConvertStorageForm #new_status-content").hide();
  });
}

function formatEta (seconds) {
  if (seconds == null) return 'unknown';
  if (seconds < 60) return `~${Math.max(1, Math.round(seconds))} s`;
  if (seconds < 3600) return `~${Math.round(seconds / 60)} min`;
  return `~${(seconds / 3600).toFixed(1)} h`;
}

function renderQueueEstimate (row) {
  if (!row || row.queue_position == null) return '';
  return `<small>queued #${row.queue_position}, ETA ${formatEta(row.eta_seconds)}</small>`;
}

function renderProgress(perc) {
  perc = (perc * 100).toFixed(1);
  return '<div class="progress"> \
            <div class="progress-bar" role="progressbar" aria-valuenow="' + perc + '" \
              aria-valuemin="0" aria-valuemax="100" style="width:'+ perc + '%"> \
              '+ perc + '%  \
            </div> \
          </<div>';
}

function populatePrioritySelect(modal) {
  $(modal + " select#priority").empty();
  if ($("#user_data").data("role") == "admin") {
    $(modal + " select#priority").append(`
      <option selected value="low">Low</option>
      <option value="default">Default</option>
      <option value="high">High</option>
    `);
  } else {
    $(modal + " select#priority").append(`
    <option selected disabled value="low">Low</option>
    `);
  }
}

function resetCreateDiskForm() {
  var modal = "#modalCreateStorageForm";
  $(modal + " #user").val("");
  $(modal + " #usage_type").val("desktop");
  $(modal + " #storage_type").val("qcow2");
  $(modal + " #size").val(10);
  $(modal + " #size_unit").val("G");
  populatePrioritySelect(modal);
}

function performMoveOperation(formData, type) {
  var url = "";
  var data = {};
  switch (formData.method) {
    case "rsync":
      switch (type) {
        case "byStoragePool":
          url = `/api/v4/item/storage/${formData.storage_id}/rsync/to-storage-pool`;
          data = {
            storage_id: formData.storage_id,
            destination_storage_pool_id: formData.storage_pool,
            priority: formData.priority,
            bwlimit: parseInt(formData.bwlimit),
            remove_source_file: formData["remove_source_file"] === "true",
          };
          break;
        case "byPath":
          url = `/api/v4/item/storage/${formData.storage_id}/rsync/to-path`;
          data = {
            storage_id: formData.storage_id,
            destination_path: formData.destination_path,
            priority: formData.priority,
            bwlimit: parseInt(formData.bwlimit),
            remove_source_file: formData["remove_source_file"] === "true",
          };
          break;
      }
      break;
    case "move":
      switch (type) {
        case "byPath":
          url = `/api/v4/item/storage/${formData.storage_id}/move/by-path`;
          data = {
            storage_id: formData.storage_id,
            dest_path: formData.destination_path,
            priority: formData.priority,
          };
          break;
      }
      break;
  }
  $.ajax({
    url: url,
    type: "PUT",
    data: JSON.stringify(data),
    contentType: "application/json",
  })
    .done(function () {
      new PNotify({
        title: "Task created successfully",
        text: `Moving storage...`,
        hide: true,
        delay: 2000,
        opacity: 1,
        type: "success",
      });
      $(".modal").modal("hide");
    })
    .fail(function (data) {
      new PNotify({
        title: `ERROR trying to move storage`,
        text: data.responseJSON
          ? data.responseJSON.description
          : "Something went wrong",
        type: "error",
        hide: true,
        icon: "fa fa-warning",
        delay: 5000,
        opacity: 1,
      });
    });
}

function populateSelectByPool(modal, pool, data, isDefault) {
  var emptySelect = true;
  $(modal + " .new_path").empty();
  var kind = $(modal + " #kind").val();
  $.each(pool.paths[kind], function (key, kindPath) {
    var category = isDefault ? "" : data.category + "/";
    if ($("#user_data").data("role") == "admin" && category) {
      $.each(pool.categories, function (key, cat) {
        optionPath = pool.mountpoint + "/" + cat + "/" + kindPath.path;
        if (data.directory_path != optionPath) {
          $(modal + " .new_path").append(`<option ${optionPath == data["directory_path"] ? 'selected' : ''} value="${optionPath}">${optionPath}</option>`);
          emptySelect = false;
        }
      });
    } else {
      optionPath = pool.mountpoint + "/" + category + kindPath.path;
      if (data.directory_path != optionPath) {
        $(modal + " .new_path").append(`<option ${optionPath == data["directory_path"] ? 'selected' : ''} value="${optionPath}">${optionPath}</option>`);
        emptySelect = false;
      }
    }
    $(modal + " #origin_path").empty().text(data["directory_path"]);
  });
  if (emptySelect) {
    $(modal + " .new_path").append(`<option selected disabled>-- No ${kind} paths available for this pool and category --</option>`);
  }
}

function populateSelectMethod(modal) {
  $(modal + " #method").empty().append(`
    <option selected value="move">mv (Recommended)</option>
    <option value="rsync">rsync</option>
  `);
}

function populateSelectAfterRSync(modal) {
  $(modal + " #after-rsync").empty().append(`
      <option selected value="true">Remove original file</option>
      <option value="false">Move original file to deleted subfolder</option>
    `);
}

function addRadioButtonsListeners() {
  $("#modalMoveStorageForm .radio-title input").on("ifChecked", function () {
    $("#modalMoveStorageForm ." + $(this).val() + "-display").show();
    if ($(this).val() == "same_pool") {
      $("#modalMoveStorageForm #method").empty().append(`
        <option selected value="move" selected>mv (Recommended)</option>
        <option value="rsync">rsync</option>
        `).trigger("change");
      $("#modalMoveStorageForm #move-from-panel").show();
      $("#modalMoveStorageForm #move-from-panel select").attr("required", true);
      $("#modalMoveStorageForm #storage_pool").attr("required", false);
      $("#modalMoveStorageForm #storage_pool").val(
        $("#modalMoveStorageForm #storage_pool-name").val()
      )
      $("#modalMoveStorageForm #storage_pool-name").trigger("change");
    } else {
      $("#modalMoveStorageForm #method").empty().append(`
        <option value="move">mv</option>
        <option value="rsync" selected>rsync (Recommended)</option>
        `).trigger("change");
      $("#modalMoveStorageForm #move-from-panel").hide();
      $("#modalMoveStorageForm #move-from-panel select").attr("required", false);
      $("#modalMoveStorageForm #storage_pool").attr("required", true);
      $("#modalMoveStorageForm #storage_pool").prop('selectedIndex', 0);
    }
  });
  $("#modalMoveStorageForm .radio-title input").on("ifUnchecked", function () {
    $("#modalMoveStorageForm ." + $(this).val() + "-display").hide();
  });
}

function addSelectStoragePoolListeners(storageData) {
  $("#modalMoveStorageForm #storage_pool").off('change').on('change', function () {
    const pool_id = $(this).val();
    $.ajax({
      url: `/api/v4/storage-pool/${pool_id}`,
      type: "GET",
    }).done(function (pool) {
      populateSelectByPool("#modalMoveStorageForm", pool, storageData, pool.is_default);
    });
  });
}

function addSelectMethodListeners() {
  $("#modalMoveStorageForm #method").on('change', function () {
    if ($(this).val() == "rsync") {
      $("#modalMoveStorageForm #rsync-display").show();
    } else {
      $("#modalMoveStorageForm #rsync-display").hide();
    }
  });
}

function resetMoveForm() {
  var modal = "#modalMoveStorageForm";
  $(modal + " select").empty();
  $(modal + " #move").iCheck("check").iCheck("update")
  $(modal + " #same_pool").iCheck("check").iCheck("update")
  populatePrioritySelect(modal);
}


function newFilterBox(item) {
  $('#filter-select').val('null');
  const operator =
    item !== 'category'
      ? `
        <select class="form-control operator-select" id="operator-${item}" style="width: 100%;">
          <option value="is" selected=""> is </option>
          <option value="is-not"> is not </option>
        </select>`
      : ''
  return `
    <div class="filter-item col-md-3 col-sm-8 col-xs-12 select2-container--focus select2-container--resize" id="filter-${item}" style="margin-bottom:20px;margin-right:10px">
      <button name="${item}" class="btn btn-delete-filter btn-xs" type="button" data-placement="top"><i class="fa fa-times" style="color:darkred"></i></button>
      <label>
        <h4>${item.charAt(0).toUpperCase() + item.slice(1).replace(/_/g, ' ')}</h4>
      </label>
      <div style="display: inline-flex;margin-left: 10px;">
        ${operator}
      </div>
      <select class="filter-box form-control" id="${item}" name="${item}[]"
      ${$('meta[id=user_data]').attr('data-role') == 'manager' && item == 'category' ? "disabled" : ""} 
      multiple="multiple"></select>
      <div class="select2-resize-handle"></div>
    </div>
  `;
}

function populateSelect(item) {
  const elem = $("#" + item)
  elem.select2();
  elem.attr("index", item);
  switch (item) {
    case ("category"):
      $.ajax({
        type: "GET",
        async: false,
        url: "/api/v4/admin/item/userschema",
        success: function (d) {
          $.each(d[item], function (pos, it) {
            if (item == 'category') { var value = it.id } else { var value = it.name }
            if ($("#" + item + " option:contains(" + it.name + ")").length == 0) {
              elem.append($('<option>').val(value).text(it.name));
            }
          });
        }
      });
      if (item == 'category') { elem.val([$('meta[id=user_data]').attr('data-categoryid')]); }
      break;
    case ("user"):
      $.each(storage_ready.data(), function (pos, it) {
        var itemName = "user_name";
        if ($("#" + item + " option:contains(" + it[itemName] + ")").length == 0) {
          elem.append($('<option>').val(it[itemName]).text(it[itemName]));
        }
      });
      break;
    case ("parent"):
      $.each(storage_ready.data(), function (pos, it) {
        var itemName = "parent";
        if ($("#" + item + " option:contains(" + it[itemName] + ")").length == 0) {
          elem.append($('<option>').val(it[itemName]).text(it[itemName]));
        }
      });
      break;
    case ("path"):
      $.each(storage_ready.data(), function (pos, it) {
        var itemName = "directory_path";
        if ($("#" + item + " option:contains(" + it[itemName] + ")").length == 0) {
          elem.append($('<option>').val(it[itemName]).text(it[itemName]));
        }
      });
      break;
    default:
      break;
  }
  elem.html(elem.children('option').sort(function (a, b) {
    return a.text.localeCompare(b.text);
  }));
}

// set the filter box category on loading the document
function initial_filters() {
  var node = newFilterBox('category');
  $('#filter-boxes').append(node);
  populateSelect('category');
  $('#filter-select').find(`option[value='category']`).remove();
}

function reloadOtherFiltersContent(table) {
  table.draw(false);
  $("#filter-boxes .filter-item[id!='filter-category']").each(function () {
    index = $(this).find(".filter-box").attr("id")
    populateSelect(index);
  });
}

function removeFilter(name) {
  if ($('#filter-' + name + ' #' + name).val() && name !== 'category') {
    var title = $('#filter-' + name + ' #' + name).attr("index");
    $('#domains').DataTable().columns().every(function () {
      header = $(this.header()).text().trim().toLowerCase();
      if (header === title) {
        this.search('').draw();
      }
    });
  }
  if (name != 'category' || $('meta[id=user_data]').attr('data-role') == 'admin') {
    $('#filter-' + name).remove();
    $('#filter-select').append(`<option value="${name}">${name.charAt(0).toUpperCase() + name.slice(1).replace(/_/g, ' ')}</option>`);
    $('#filter-select').children('option').sort(function (a, b) {
      if (a.value === 'null') {
        return -1;
      } else if (b.value === 'null') {
        return 1;
      } else {
        return a.text.localeCompare(b.text);
      }
    }).appendTo('#filter-select'); $('#filter-select').val('null');
  }
}





// How many disks one bulk dig_holes may name: the API refuses more.
const DIG_HOLES_BATCH_MAX = 50;

// UI action -> the disk action name search-info serves in allowed_actions
function storageRegistryAction (uiAction) {
  const names = {
    'dig-holes': 'dig_holes',
    'check-integrity': 'check_integrity',
    increase: 'resize',
    create: 'derive'
  };
  return names[uiAction] || uiAction;
}

// Only search-info carries allowed_actions; without them the API refuses anyway.
function storageActionAllowed (row, uiAction) {
  if (!row || !Array.isArray(row.allowed_actions)) {
    return true;
  }
  return row.allowed_actions.includes(storageRegistryAction(uiAction));
}

function storageModalButtonAllowed (row, className) {
  const match = /btn-modal-([a-z_-]+)/.exec(className || '');
  if (!match) {
    return true;
  }
  // search-info cannot tell a header-only base, so a read-only disk is offered the dig and the API decides.
  if (match[1] === 'dig-holes' && row.status === 'ready' &&
      Array.isArray(row.perms) && !row.perms.includes('w')) {
    return true;
  }
  if (!Array.isArray(row.allowed_actions)) {
    return row.status === 'ready' || match[1] === 'find' || match[1] === 'delete';
  }
  return storageActionAllowed(row, match[1]);
}

// One line per reason a disk was refused, naming a few of the disks.
function storageBatchReport (data, examples = 3) {
  const refused = data.results.filter(r => !r.task_id);
  const byCode = {};
  refused.forEach(r => (byCode[r.description_code] = byCode[r.description_code] || []).push(r));
  const lines = [`Queued on ${data.queued} of ${data.results.length} disk(s).`];
  Object.entries(byCode).sort((a, b) => b[1].length - a[1].length).forEach(([code, rows]) => {
    const shown = rows.slice(0, examples).map(r => r.storage_id).join(', ') + (rows.length > examples ? ', ...' : '');
    lines.push(`${rows.length} refused: ${code} (${shown})${rows.length === 1 && rows[0].message ? ': ' + rows[0].message : ''}`);
  });
  return { refused: refused.length, text: storageNoticeHtml(lines.join('\n')) };
}

function storageNoticeHtml (text) {
  const escape = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(text).replace(/[&<>"']/g, c => escape[c]).replace(/\n/g, '<br>');
}

// A row offers what its own fields allow; anything else is the API's to refuse.
function storageRowActions (row) {
  const id = row.id;
  const buttons = [
    `<button type="button" data-id="${id}" class="btn btn-pill-right btn-info btn-xs btn-find" title="Find in storage"><i class="fa fa-search"></i></button>`,
  ];
  if (row.status === 'ready') {
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-danger btn-xs btn-delete-scheduler" title="Delete scheduler"><i class="fa fa-calendar-times-o"></i></button>`);
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-info btn-xs btn-check-integrity" title="Check integrity (qemu-img check)"><i class="fa fa-stethoscope"></i></button>`);
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-info btn-xs btn-zero-scan-now" title="Count the zero blocks a dig would give back (reads the whole file)"><i class="fa fa-calculator"></i></button>`);
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-primary btn-xs btn-sparsify-now" title="Sparsify disk (costly)"><i class="fa fa-compress"></i></button>`);
    // a read-only disk may be a base its descendants read: offer the dig, the API decides
    const digMaybeBase = Array.isArray(row.perms) && !row.perms.includes('w') ? ' data-maybe-base="1"' : '';
    buttons.push(`<button type="button" data-id="${id}"${digMaybeBase} class="btn btn-pill-right btn-primary btn-xs btn-dig-holes-now" title="Give back zero blocks of a stopped desktop's disk, or prepare a verified dug copy of a base its descendants read (costly; the content does not change)"><i class="fa fa-eraser"></i></button>`);
  }
  if ((row.status === 'ready' || row.status === 'damaged') && row.pending_actions && row.pending_actions.swap_base) {
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-success btn-xs btn-base-change-apply" title="Swap the prepared and verified copy in (every derived desktop must be stopped)"><i class="fa fa-exchange"></i></button>`);
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-default btn-xs btn-base-change-discard" title="Discard the prepared copy"><i class="fa fa-times"></i></button>`);
  }
  if (row.status === 'ready' && row.pending_actions && row.pending_actions.repair_leaks) {
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-warning btn-xs btn-repair-leaks" title="Repair leaks (qemu-img check -r leaks)"><i class="fa fa-medkit"></i></button>`);
  }
  if (row.last_task_id) {
    buttons.push(`<button type="button" data-id="${id}" data-task="${row.last_task_id}" class="btn btn-pill-right btn-warning btn-xs btn-retry-task" title="Retry task"><i class="fa fa-refresh"></i></button>`);
  }
  if (row.status === 'orphan') {
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-danger btn-xs btn-delete-orphan" title="Delete orphan storage"><i class="fa fa-trash"></i></button>`);
  }
  if (row.status === 'damaged') {
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-warning btn-xs btn-repair-leaks" title="Repair leaks (qemu-img check -r leaks)"><i class="fa fa-medkit"></i></button>`);
    buttons.push(`<button type="button" data-id="${id}" class="btn btn-pill-right btn-danger btn-xs btn-repair-all" title="Repair all (costly: qemu-img check -r all)"><i class="fa fa-wrench"></i></button>`);
  }
  return buttons;
}
