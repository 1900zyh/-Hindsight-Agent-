"""Metadata-only routing for an existing unique Hindsight model-call extension.

The owner loads this extension once before constructing its dedicated engine,
or delegates record/record_operation from its existing extension. Never install
a second ModelCallRecorder on an already instrumented engine. No content from a
ModelCall is retained here. Counts are engine-reported, not provider invoices.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from hindsight_api.extensions.model_call import ModelCall,ModelCallExtension,OperationRun

CURRENT_CAPTURE=ContextVar('guard_maintenance_usage_capture',default=None)


class MaintenanceUsageExtension(ModelCallExtension):
    def record(self,call):
        capture=CURRENT_CAPTURE.get()
        if capture is None:return
        if capture.closed:
            capture.reject_late();return
        try:
            if not isinstance(call,ModelCall) or not call.operation_id:
                capture.invalid=True;return
            # All-zero values can mean missing provider usage in this engine.
            # Keep the reservation unless the owned adapter proves no call ran.
            if call.input_tokens+call.output_tokens+call.thoughts_tokens==0:
                capture.invalid=True
            capture.record(call_id=call.id,bank=call.bank_id,input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,thoughts_tokens=call.thoughts_tokens,
                cached_tokens=call.cached_input_tokens)
            capture.call_operations[call.id]=call.operation_id
        except Exception:
            # Engine ignores extension exceptions. Latch locally so lost usage
            # still prevents a zero-cost settlement instead of silently passing.
            capture.invalid=True

    def record_operation(self,run):
        capture=CURRENT_CAPTURE.get()
        if capture is None:return
        if capture.closed:
            capture.reject_late();return
        if (not isinstance(run,OperationRun) or run.bank_id!=capture.bank or
                type(run.model_calls) is not int or run.model_calls<0):
            capture.invalid=True;return
        value=(run.parent_id,run.model_calls)
        if run.id in capture.operations and capture.operations[run.id]!=value:
            capture.invalid=True
        capture.operations[run.id]=value


@contextmanager
def capture_engine_usage(capture):
    """Correlate completed child runs and model calls across one owned await.

    All tasks must join before leaving. A later inherited task sees closed and
    invalidates its receipt. This adapter introduces no global recorder or sink.
    """
    if CURRENT_CAPTURE.get() is not None:raise RuntimeError('nested maintenance capture')
    capture.call_operations={};capture.operations={}
    token=CURRENT_CAPTURE.set(capture)
    try:
        yield capture
    finally:
        CURRENT_CAPTURE.reset(token)
        operations=capture.operations
        if (not operations or any(op not in operations for op in capture.call_operations.values()) or
                sum(row[1] for row in operations.values())!=len(capture.calls) or
                any(parent is not None and parent not in operations for parent,_ in operations.values())):
            capture.invalid=True
        # A complete engine operation tree with no calls is observable no-cost.
        if operations and not capture.calls and all(n==0 for _,n in operations.values()):
            capture.mark_no_calls()
