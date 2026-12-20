import { useState, useCallback } from 'preact/hooks';
import { ApiError, api, freshIdempotencyKey } from './http';

export interface MutationState {
  busy: boolean;
  error: string | null;
  errorCode: string | null;
  uncertain: boolean;
  pendingOperationId: string | null;
}

export function useSafeMutation() {
  const [state, setState] = useState<MutationState>({
    busy: false,
    error: null,
    errorCode: null,
    uncertain: false,
    pendingOperationId: null,
  });

  const reset = useCallback(() => {
    setState({
      busy: false,
      error: null,
      errorCode: null,
      uncertain: false,
      pendingOperationId: null,
    });
  }, []);

  const run = useCallback(
    async <T>(fn: (idempotencyKey: string) => Promise<T>): Promise<T | null> => {
      const key = freshIdempotencyKey();
      setState({
        busy: true,
        error: null,
        errorCode: null,
        uncertain: false,
        pendingOperationId: null,
      });
      try {
        const result = await fn(key);
        setState({
          busy: false,
          error: null,
          errorCode: null,
          uncertain: false,
          pendingOperationId: null,
        });
        return result;
      } catch (err) {
        if (err instanceof ApiError) {
          if (err.code === 'VALIDATION_PENDING' && typeof err.details.operation_id === 'string') {
            const opId = err.details.operation_id;
            setState({
              busy: true,
              error: null,
              errorCode: 'VALIDATION_PENDING',
              uncertain: false,
              pendingOperationId: opId,
            });
            // Poll operation until settled, then retry ONCE with the SAME idempotency key.
            const deadline = Date.now() + 25000;
            while (Date.now() < deadline) {
              await new Promise((r) => setTimeout(r, 700));
              try {
                const op = await api.get<{ state?: string }>(
                  `/api/operations/${encodeURIComponent(opId)}`,
                );
                if (
                  op.state &&
                  !['queued', 'running', 'reconnecting', 'cancelling'].includes(op.state)
                ) {
                  break;
                }
              } catch {
                break;
              }
            }
            try {
              const retried = await fn(key);
              setState({
                busy: false,
                error: null,
                errorCode: null,
                uncertain: false,
                pendingOperationId: null,
              });
              return retried;
            } catch (retryErr) {
              const e =
                retryErr instanceof ApiError
                  ? retryErr
                  : new ApiError(0, 'ERROR', String(retryErr));
              setState({
                busy: false,
                error: e.message,
                errorCode: e.code,
                uncertain: e.uncertain,
                pendingOperationId: opId,
              });
              return null;
            }
          }
          setState({
            busy: false,
            error: err.message,
            errorCode: err.code,
            uncertain: err.uncertain,
            pendingOperationId:
              typeof err.details.operation_id === 'string' ? err.details.operation_id : null,
          });
          return null;
        }
        setState({
          busy: false,
          error: err instanceof Error ? err.message : String(err),
          errorCode: 'UNKNOWN',
          uncertain: false,
          pendingOperationId: null,
        });
        return null;
      }
    },
    [],
  );

  return { ...state, run, reset };
}
