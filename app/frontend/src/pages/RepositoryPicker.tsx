import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

// "owner/name", the way GitHub writes a repository.
const REPOSITORY_PATTERN = /^[\w.-]+\/[\w.-]+$/;

// The start page: type a repository and open its page.
export function RepositoryPicker() {
  const [repository, setRepository] = useState("");
  const navigate = useNavigate();
  const valid = REPOSITORY_PATTERN.test(repository.trim());

  function open(event: FormEvent) {
    event.preventDefault();
    if (valid) {
      navigate(`/repos/${repository.trim()}`);
    }
  }

  return (
    <form className="picker" onSubmit={open}>
      <label htmlFor="repository">Repository</label>
      <input
        id="repository"
        placeholder="owner/name"
        value={repository}
        onChange={(event) => setRepository(event.target.value)}
      />
      <button type="submit" disabled={!valid}>
        Open
      </button>
    </form>
  );
}
