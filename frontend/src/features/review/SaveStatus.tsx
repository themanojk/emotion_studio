import { ApiError } from "../../api/hooks";

type Props = {
  error: Error | null;
  isSuccess: boolean;
  onReload: () => void;
};

/** What happened to the last save: the API's message, or for 409 a way to reload. */
export function SaveStatus({ error, isSuccess, onReload }: Props) {
  if (error instanceof ApiError && error.status === 409)
    return (
      <p role="alert" className="text-sm text-red-700">
        This clip changed elsewhere since you opened it. Reload to see the latest version, then
        apply your change again.{" "}
        <button type="button" className="underline" onClick={onReload}>
          Reload
        </button>
      </p>
    );
  if (error)
    return (
      <p role="alert" className="text-sm text-red-700">
        Not saved: {error.message}
      </p>
    );
  if (isSuccess)
    return (
      <p role="status" className="text-sm text-emerald-800">
        Saved.
      </p>
    );
  return null;
}
