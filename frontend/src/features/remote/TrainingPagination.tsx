import { Button } from "@/components/ui/button";

type Props = {
  name: string;
  total: number;
  page: number;
  size: number;
  onChange: (page: number) => void;
};
export function TrainingPagination({ name, total, page, size, onChange }: Props) {
  const pages = Math.max(1, Math.ceil(total / size));
  return (
    <nav aria-label={`${name} pages`} className="flex flex-wrap items-center gap-3 text-sm">
      <span>
        {total ? (page - 1) * size + 1 : 0}–{Math.min(page * size, total)} of {total}{" "}
        {name.toLowerCase()}
      </span>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={page <= 1}
        aria-label={`Previous ${name.toLowerCase()} page`}
        onClick={() => onChange(page - 1)}
      >
        Previous
      </Button>
      <span>
        Page {page} of {pages}
      </span>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={page >= pages}
        aria-label={`Next ${name.toLowerCase()} page`}
        onClick={() => onChange(page + 1)}
      >
        Next
      </Button>
    </nav>
  );
}
