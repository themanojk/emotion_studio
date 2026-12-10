import { Link } from "react-router";

type Props = { blocking: Record<string, number> };

// the open gates people meet most, in words, with where to clear them
const HELP: Record<string, { say: string; to: string; where: string }> = {
  "rights not approved": {
    say: "rights for the recording are not set",
    to: "/review?status=all",
    where: "open any of its clips → Rights → Save for the recording (once covers all its clips)",
  },
  "expressive span needs a second listener": {
    say: "a second, different listener has not confirmed the laughter",
    to: "/review?status=second_listen",
    where: "switch “Reviewing as” to another person, then the Second listener queue",
  },
};

/** Why approved clips are not training-ready yet, and where to fix it. */
export function Blocking({ blocking }: Props) {
  const rows = Object.entries(blocking);
  if (rows.length === 0) return null;
  return (
    <div className="basis-full space-y-2 rounded-lg border bg-muted/40 p-3 text-sm">
      <p className="font-medium">What holds approved clips back from training-ready</p>
      <ul className="space-y-1.5">
        {rows.map(([gate, n]) => {
          const h = HELP[gate];
          return (
            <li key={gate}>
              <span className="tabular-nums font-medium">{n}</span> clip{n === 1 ? "" : "s"}:{" "}
              {h ? (
                <>
                  {h.say}.{" "}
                  <Link to={h.to} className="text-primary underline">
                    Fix
                  </Link>
                  <span className="text-muted-foreground">: {h.where}.</span>
                </>
              ) : (
                <>
                  {gate}.{" "}
                  <Link to="/review" className="text-primary underline">
                    Finish in Review
                  </Link>{" "}
                  <span className="text-muted-foreground">
                    (A on the clip saves its whole review).
                  </span>
                </>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
