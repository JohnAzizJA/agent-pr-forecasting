import { useParams } from "react-router-dom";

// One page per repository. Empty for now: each view story adds its section here.
export function RepositoryPage() {
  const { owner, name } = useParams();

  return (
    <section>
      <h1>
        {owner}/{name}
      </h1>
      <p className="empty">Nothing to show yet.</p>
    </section>
  );
}
