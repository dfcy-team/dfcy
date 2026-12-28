import {flashRequest} from '../../api/lazadaFlash';

// Keep the same request ID when the response is lost. A changed payload is a new preview.
export function batchRequest() {
  let previous, id;
  return async data => {
    const key = JSON.stringify(data);
    if (key !== previous) {
      id = crypto.randomUUID();
      previous = key;
    }
    const result = await flashRequest('lazada/batches/', 'post', {...data, request_id:id});
    previous = null;
    return result.id;
  };
}
