// Only request fields supported by the existing worker endpoint. No employee/approval override.
export function correctionRequest(form) {
  const reason = form.reason.trim();
  if (reason.length < 5 || reason.length > 500) throw new Error('reasonInvalid');
  if (!/^\d{4}-\d{2}-\d{2}$/.test(form.work_date) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(form.clock_time)) throw new Error('timeInvalid');
  const warehouse_code = form.warehouse_code.trim().toUpperCase();
  if (!warehouse_code || warehouse_code.length > 10) throw new Error('siteInvalid');
  if (!['add', 'void'].includes(form.kind) || !['in', 'out'].includes(form.clock_type)) throw new Error('timeInvalid');
  const day_offset = Number(form.day_offset);
  if (![0, 1].includes(day_offset)) throw new Error('timeInvalid');
  const result = { kind: form.kind, clock_type: form.clock_type, work_date: form.work_date, clock_time: form.clock_time,
    warehouse_code, reason, day_offset };
  if (form.kind === 'void') {
    const event_id = Number(form.event_id);
    if (!Number.isSafeInteger(event_id) || event_id < 1) throw new Error('eventInvalid');
    result.event_id = event_id;
  }
  if (form.time_fold !== '') {
    if (!['0', '1'].includes(String(form.time_fold))) throw new Error('timeInvalid');
    result.time_fold = Number(form.time_fold);
  }
  return result;
}
export function canAcknowledge(row) { return row.status === 'applied' && row.worker_status === 'pending'; }
export async function sendCorrection(api, token, action, { form, row, reason } = {}) {
  const root = '/api/v1/clock/corrections';
  const checked = async promise => {
    const result = await promise;
    if (!result || !Number.isSafeInteger(result.id) || result.id < 1) throw new Error('unknown');
    return result;
  };
  if (action === 'request') return checked(api(`${root}/request`, { method: 'POST', token, body: correctionRequest(form) }));
  if (!['confirm', 'object'].includes(action) || !canAcknowledge(row) || !Number.isSafeInteger(row.id) || row.id < 1) throw new Error('stateInvalid');
  const options = { method: 'POST', token };
  if (action === 'object') {
    if (reason.trim().length < 5 || reason.trim().length > 500) throw new Error('reasonInvalid');
    options.body = { reason: reason.trim() };
  }
  return checked(api(`${root}/${row.id}/${action}`, options));
}
