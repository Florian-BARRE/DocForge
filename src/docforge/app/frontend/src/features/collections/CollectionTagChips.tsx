// ====== Code Summary ======
// A collection's `tags` rendered as small muted chips — steel/dim, never forge orange (brand.md: a
// stored tag is metadata at rest, not the one active thing). Truncates to a handful with a "+N"
// overflow pill (its title lists the rest) so a heavily-tagged collection never crowds the fleet
// card. Untagged (`[]`) renders nothing. The `incomplete-import` tag (a collection an unfinished
// import left behind, kept for the user to check or delete) is always shown first, as a warning.

import { Chip } from "../../components/Chip";

const MAX_TAGS_SHOWN = 3;

/** The tag an unfinished import leaves on the collection it created (set by the worker). */
export const INCOMPLETE_IMPORT_TAG = "incomplete-import";

interface CollectionTagChipsProps {
  tags: string[];
}

export function CollectionTagChips({ tags }: CollectionTagChipsProps) {
  if (tags.length === 0) return null;

  const incomplete = tags.includes(INCOMPLETE_IMPORT_TAG);
  const others = tags.filter((tag) => tag !== INCOMPLETE_IMPORT_TAG);
  const shown = others.slice(0, MAX_TAGS_SHOWN);
  const overflowCount = others.length - shown.length;

  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
      {incomplete && (
        <Chip tone="warn" title="An import did not finish: check this collection, and delete it if it is not wanted">
          {INCOMPLETE_IMPORT_TAG}
        </Chip>
      )}
      {shown.map((tag) => (
        <Chip key={tag} tone="dim">{tag}</Chip>
      ))}
      {overflowCount > 0 && (
        <Chip tone="dim" title={others.slice(MAX_TAGS_SHOWN).join(", ")}>+{overflowCount}</Chip>
      )}
    </div>
  );
}
