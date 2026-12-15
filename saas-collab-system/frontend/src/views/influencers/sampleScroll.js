// Element Plus mirrors body scroll to the header, but not header scrolling back to the body.
export function bindSampleScroll(root) {
  const head = root?.querySelector?.('.el-table__header-wrapper');
  const body = root?.querySelector?.('.el-table__body-wrapper .el-scrollbar__wrap');
  if (!head || !body) return () => {};

  function align() {
    if (head.scrollLeft !== body.scrollLeft) head.scrollLeft = body.scrollLeft;
  }
  function fromHeader() {
    if (Math.abs(body.scrollLeft - head.scrollLeft) >= 1) body.scrollLeft = head.scrollLeft;
    align();
  }
  function wheel(event) {
    const delta = event.deltaX || (event.shiftKey ? event.deltaY : 0);
    if (!delta || event.ctrlKey || body.scrollWidth <= body.clientWidth) return;
    event.preventDefault();
    event.stopPropagation();
    body.scrollLeft += delta * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? body.clientWidth : 1);
    align();
  }

  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(align) : null;
  observer?.observe(body);
  head.addEventListener('wheel', wheel, { capture: true, passive: false });
  head.addEventListener('scroll', fromHeader);
  body.addEventListener('scroll', align);
  align();
  return () => {
    observer?.disconnect();
    head.removeEventListener('wheel', wheel, true);
    head.removeEventListener('scroll', fromHeader);
    body.removeEventListener('scroll', align);
  };
}
