"use client";

import { useEffect, useState } from "react";
import { Select } from "antd";
import { listWorkspaces, Workspace } from "@/services/agentfsService";
import log from "@/lib/logger";

const { Option } = Select;

interface WorkspaceSelectorProps {
  /** Currently active workspace name, or null for none. */
  value: string | null;
  /** Called when the user picks a workspace (or clears the selection). */
  onChange: (workspaceName: string | null) => void;
  /** Optional CSS class applied to the Select element. */
  className?: string;
}

/**
 * WorkspaceSelector — slim dropdown rendered in the chat header.
 *
 * Fetches the user's workspaces once on mount and presents them in an
 * Ant Design Select (matching the rest of the Nexent UI).  Selecting
 * "(no workspace)" clears the active workspace.
 */
export function WorkspaceSelector({
  value,
  onChange,
  className,
}: WorkspaceSelectorProps) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    setLoading(true);
    listWorkspaces()
      .then(setWorkspaces)
      .catch((err) => log.error("WorkspaceSelector: failed to load workspaces", err))
      .finally(() => setLoading(false));
  }, []);

  return (
    <Select
      loading={loading}
      value={value ?? ""}
      onChange={(v: string) => onChange(v === "" ? null : v)}
      className={className}
      style={{ minWidth: 160 }}
      size="small"
      variant="borderless"
    >
      <Option value="">(no workspace)</Option>
      {workspaces.map((ws) => (
        <Option
          key={`${ws.agent_id}/${ws.name}`}
          value={ws.name}
          title={`${ws.agent_id}/${ws.name}`}
        >
          {ws.agent_id}/{ws.name}
        </Option>
      ))}
    </Select>
  );
}
