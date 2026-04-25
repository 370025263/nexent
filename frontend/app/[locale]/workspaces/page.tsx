"use client";

import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  App,
  Button,
  Divider,
  Empty,
  Input,
  List,
  Modal,
  Select,
  Space,
  Spin,
  Tag,
  Tooltip,
  Typography,
  Upload,
} from "antd";
import {
  DeleteOutlined,
  EyeOutlined,
  FolderOpenOutlined,
  PlusOutlined,
  ShareAltOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import { motion } from "framer-motion";

import {
  createWorkspace,
  deleteWorkspace,
  FileEntry,
  grantFile,
  listFiles,
  listWorkspaces,
  previewFile,
  revokeFile,
  shareLs,
  uploadFile,
  Workspace,
  Grant,
} from "@/services/agentfsService";
import { listUsers, User } from "@/services/userService";
import { useAuthorizationContext } from "@/components/providers/AuthorizationProvider";
import log from "@/lib/logger";

const { Title, Text } = Typography;

// ─── Page component ──────────────────────────────────────────────────────────

/**
 * WorkspacesPage — full-page management UI for AgentFS workspaces.
 *
 * Layout:
 *   Left sidebar  — workspace list with delete buttons + "New" button
 *   Right panel   — file tree for the selected workspace with upload /
 *                   share / preview actions per file
 */
export default function WorkspacesPage() {
  const { message, modal } = App.useApp();
  const { user: currentUser } = useAuthorizationContext();

  // ── workspace state ──────────────────────────────────────────────────────
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [wsLoading, setWsLoading] = useState(false);
  const [selectedWs, setSelectedWs] = useState<Workspace | null>(null);

  // ── file state ───────────────────────────────────────────────────────────
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [filesLoading, setFilesLoading] = useState(false);
  const [currentPath, setCurrentPath] = useState<string>("");

  // ── create workspace modal ───────────────────────────────────────────────
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  // ── user map: uuid -> display label (email or username) ─────────────────
  const [userMap, setUserMap] = useState<Map<string, string>>(new Map());
  const [userOptions, setUserOptions] = useState<{ value: string; label: string }[]>([]);

  // ── share modal ──────────────────────────────────────────────────────────
  const [shareFile, setShareFile] = useState<FileEntry | null>(null);
  const [shareOpen, setShareOpen] = useState(false);
  const [grantee, setGrantee] = useState<string | undefined>(undefined);
  const [grantMode, setGrantMode] = useState<"read" | "write">("read");
  const [grants, setGrants] = useState<Grant[]>([]);
  const [grantsLoading, setGrantsLoading] = useState(false);
  const [granting, setGranting] = useState(false);

  // ── preview modal ────────────────────────────────────────────────────────
  const [previewOpen, setPreviewOpen] = useState(false);
  const [previewContent, setPreviewContent] = useState<string>("");
  const [previewMime, setPreviewMime] = useState<string>("");
  const [previewName, setPreviewName] = useState<string>("");
  const [previewLoading, setPreviewLoading] = useState(false);

  // ── load workspaces ──────────────────────────────────────────────────────
  const loadWorkspaces = useCallback(async () => {
    setWsLoading(true);
    try {
      const ws = await listWorkspaces();
      setWorkspaces(ws);
    } catch (err) {
      log.error("WorkspacesPage: loadWorkspaces failed", err);
      message.error("Failed to load workspaces");
    } finally {
      setWsLoading(false);
    }
  }, [message]);

  useEffect(() => {
    loadWorkspaces();
  }, [loadWorkspaces]);

  // Load tenant user list once for grantee display
  useEffect(() => {
    const tenantId = currentUser?.tenantId ?? null;
    if (!tenantId) return;
    listUsers(tenantId).then(({ users }) => {
      const map = new Map<string, string>();
      const opts: { value: string; label: string }[] = [];
      users.forEach((u: User) => {
        const display = u.username || u.email || u.id;
        map.set(u.id, display);
        opts.push({ value: u.id, label: `${display} (${u.id.slice(0, 8)}…)` });
      });
      setUserMap(map);
      setUserOptions(opts);
    }).catch((err) => {
      log.error("WorkspacesPage: listUsers failed", err);
    });
  }, [currentUser?.tenantId]);

  // ── load files for selected workspace ────────────────────────────────────
  const loadFiles = useCallback(
    async (ws: Workspace, path?: string) => {
      const target = path ?? ws.path;
      setFilesLoading(true);
      try {
        const entries = await listFiles(target);
        setFiles(entries);
        setCurrentPath(target);
      } catch (err) {
        log.error("WorkspacesPage: listFiles failed", err);
        message.error("Failed to load files");
      } finally {
        setFilesLoading(false);
      }
    },
    [message]
  );

  const handleSelectWorkspace = (ws: Workspace) => {
    setSelectedWs(ws);
    loadFiles(ws);
  };

  // ── delete workspace ─────────────────────────────────────────────────────
  const handleDeleteWorkspace = (ws: Workspace) => {
    modal.confirm({
      title: "Delete workspace",
      content: `Delete "${ws.name}"? This cannot be undone.`,
      okText: "Delete",
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await deleteWorkspace(ws.user_id, ws.name);
          message.success("Workspace deleted");
          if (selectedWs?.path === ws.path) {
            setSelectedWs(null);
            setFiles([]);
            setCurrentPath("");
          }
          loadWorkspaces();
        } catch (err) {
          log.error("WorkspacesPage: deleteWorkspace failed", err);
          message.error("Failed to delete workspace");
        }
      },
    });
  };

  // ── create workspace ─────────────────────────────────────────────────────
  const handleCreate = async () => {
    if (!newName.trim()) {
      message.warning("Workspace name is required");
      return;
    }
    setCreating(true);
    try {
      await createWorkspace(newName.trim());
      message.success("Workspace created");
      setCreateOpen(false);
      setNewName("");
      loadWorkspaces();
    } catch (err) {
      log.error("WorkspacesPage: createWorkspace failed", err);
      message.error("Failed to create workspace");
    } finally {
      setCreating(false);
    }
  };

  // ── upload file ───────────────────────────────────────────────────────────
  const handleUpload = async (file: File) => {
    if (!currentPath) return false;
    try {
      await uploadFile(currentPath, file);
      message.success(`Uploaded ${file.name}`);
      if (selectedWs) loadFiles(selectedWs, currentPath);
    } catch (err) {
      log.error("WorkspacesPage: uploadFile failed", err);
      message.error("Upload failed");
    }
    // Prevent antd from doing its own upload request
    return false;
  };

  // ── preview file ──────────────────────────────────────────────────────────
  const handlePreview = async (entry: FileEntry) => {
    const path = `${currentPath}/${entry.name}`;
    setPreviewName(entry.name);
    setPreviewContent("");
    setPreviewMime("");
    setPreviewOpen(true);
    setPreviewLoading(true);
    try {
      const res = await previewFile(path);
      const ct = res.headers.get("content-type") ?? "application/octet-stream";
      setPreviewMime(ct);
      if (ct.startsWith("image/")) {
        const blob = await res.blob();
        setPreviewContent(URL.createObjectURL(blob));
      } else {
        const text = await res.text();
        setPreviewContent(text);
      }
    } catch (err) {
      log.error("WorkspacesPage: previewFile failed", err);
      message.error("Preview failed");
      setPreviewOpen(false);
    } finally {
      setPreviewLoading(false);
    }
  };

  // ── share panel ───────────────────────────────────────────────────────────
  const handleOpenShare = async (entry: FileEntry) => {
    const path = `${currentPath}/${entry.name}`;
    setShareFile(entry);
    setGrantee(undefined);
    setGrantMode("read");
    setShareOpen(true);
    setGrantsLoading(true);
    try {
      const g = await shareLs(path);
      setGrants(g);
    } catch (err) {
      log.error("WorkspacesPage: shareLs failed", err);
      setGrants([]);
    } finally {
      setGrantsLoading(false);
    }
  };

  const handleGrant = async () => {
    if (!shareFile || !grantee) {
      message.warning("Please select a user to share with");
      return;
    }
    const path = `${currentPath}/${shareFile.name}`;
    setGranting(true);
    try {
      const g = await grantFile(path, grantee, grantMode);
      setGrants((prev) => [...prev.filter((x) => x.grantee_user_id !== g.grantee_user_id), g]);
      setGrantee(undefined);
      message.success("Grant saved");
    } catch (err) {
      log.error("WorkspacesPage: grantFile failed", err);
      message.error("Failed to grant access");
    } finally {
      setGranting(false);
    }
  };

  const handleRevoke = async (g: Grant) => {
    if (!shareFile) return;
    const path = `${currentPath}/${shareFile.name}`;
    try {
      await revokeFile(path, g.grantee_user_id);
      setGrants((prev) => prev.filter((x) => x.grantee_user_id !== g.grantee_user_id));
      message.success("Access revoked");
    } catch (err) {
      log.error("WorkspacesPage: revokeFile failed", err);
      message.error("Failed to revoke access");
    }
  };

  // ── navigate into sub-directory ───────────────────────────────────────────
  const handleBrowseDir = (entry: FileEntry) => {
    if (!entry.is_dir || !selectedWs) return;
    loadFiles(selectedWs, `${currentPath}/${entry.name}`);
  };

  // ─── render ──────────────────────────────────────────────────────────────

  return (
    <App>
      <div className="flex h-full w-full overflow-hidden">
        {/* ── LEFT sidebar ── */}
        <div className="w-72 flex-shrink-0 border-r flex flex-col p-4 gap-3">
          <div className="flex items-center justify-between">
            <Title level={5} className="!mb-0">
              Workspaces
            </Title>
            <Button
              type="primary"
              size="small"
              icon={<PlusOutlined />}
              onClick={() => setCreateOpen(true)}
            >
              New
            </Button>
          </div>

          <Divider className="!my-1" />

          {wsLoading ? (
            <div className="flex justify-center mt-4">
              <Spin />
            </div>
          ) : workspaces.length === 0 ? (
            <Empty
              description="No workspaces yet"
              image={Empty.PRESENTED_IMAGE_SIMPLE}
            >
              <Button size="small" onClick={() => setCreateOpen(true)}>
                Create one
              </Button>
            </Empty>
          ) : (
            <List
              dataSource={workspaces}
              size="small"
              renderItem={(ws) => (
                <List.Item
                  className={`cursor-pointer rounded px-2 transition-colors ${
                    selectedWs?.path === ws.path
                      ? "bg-blue-50"
                      : "hover:bg-gray-50"
                  }`}
                  onClick={() => handleSelectWorkspace(ws)}
                  actions={[
                    <Button
                      key="del"
                      type="text"
                      danger
                      size="small"
                      icon={<DeleteOutlined />}
                      onClick={(e) => {
                        e.stopPropagation();
                        handleDeleteWorkspace(ws);
                      }}
                    />,
                  ]}
                >
                  <List.Item.Meta
                    title={
                      <Text ellipsis className="text-sm">
                        {ws.name}
                      </Text>
                    }
                  />
                </List.Item>
              )}
            />
          )}
        </div>

        {/* ── RIGHT file panel ── */}
        <div className="flex-1 flex flex-col p-4 overflow-auto">
          {!selectedWs ? (
            <div className="flex flex-1 items-center justify-center">
              <Empty description="Select a workspace to browse its files" />
            </div>
          ) : (
            <>
              <div className="flex items-center justify-between mb-3">
                <Text type="secondary" className="text-xs break-all">
                  {currentPath}
                </Text>
                <Upload
                  showUploadList={false}
                  beforeUpload={handleUpload as any}
                  multiple={false}
                >
                  <Button size="small" icon={<UploadOutlined />}>
                    Upload
                  </Button>
                </Upload>
              </div>

              {filesLoading ? (
                <div className="flex justify-center mt-8">
                  <Spin />
                </div>
              ) : files.length === 0 ? (
                <Empty
                  description="No files in this workspace"
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                />
              ) : (
                <List
                  dataSource={files}
                  size="small"
                  renderItem={(entry) => (
                    <List.Item
                      actions={[
                        ...(entry.is_dir
                          ? [
                              <Button
                                key="open"
                                type="text"
                                size="small"
                                icon={<FolderOpenOutlined />}
                                onClick={() => handleBrowseDir(entry)}
                              />,
                            ]
                          : [
                              <Button
                                key="preview"
                                type="text"
                                size="small"
                                icon={<EyeOutlined />}
                                onClick={() => handlePreview(entry)}
                              />,
                              <Button
                                key="share"
                                type="text"
                                size="small"
                                icon={<ShareAltOutlined />}
                                onClick={() => handleOpenShare(entry)}
                              />,
                            ]),
                      ]}
                    >
                      <List.Item.Meta
                        title={
                          <Space size={4}>
                            {entry.is_dir ? (
                              <Tag color="blue">DIR</Tag>
                            ) : (
                              <Tag>FILE</Tag>
                            )}
                            <Text className="text-sm">{entry.name}</Text>
                          </Space>
                        }
                        description={
                          <Space size={8}>
                            {!entry.is_dir && (
                              <span>{(entry.size / 1024).toFixed(1)} KB</span>
                            )}
                            <span className="text-xs text-gray-500">
                              {entry.last_modifier_user_id
                                ? `${entry.last_modifier_user_id.slice(0, 8)} · ${
                                    entry.last_modified_at
                                      ? new Date(entry.last_modified_at * 1000).toLocaleString()
                                      : "—"
                                  }`
                                : "—"}
                            </span>
                          </Space>
                        }
                      />
                    </List.Item>
                  )}
                />
              )}
            </>
          )}
        </div>
      </div>

      {/* ── Create workspace modal ── */}
      <Modal
        title="Create workspace"
        open={createOpen}
        onOk={handleCreate}
        confirmLoading={creating}
        onCancel={() => setCreateOpen(false)}
        okText="Create"
      >
        <Space direction="vertical" className="w-full" size="middle">
          <div>
            <label className="text-sm font-medium mb-1 block">Workspace name</label>
            <Input
              placeholder="e.g. docs"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              onPressEnter={handleCreate}
            />
          </div>
        </Space>
      </Modal>

      {/* ── Share modal ── */}
      <Modal
        title={`Share: ${shareFile?.name ?? ""}`}
        open={shareOpen}
        onCancel={() => setShareOpen(false)}
        footer={null}
        width={480}
      >
        <Space direction="vertical" className="w-full" size="middle">
          <div className="flex gap-2">
            <Select
              showSearch
              allowClear
              placeholder="Select user to share with"
              value={grantee}
              onChange={(val) => setGrantee(val)}
              options={userOptions}
              filterOption={(input, option) =>
                (option?.label as string)?.toLowerCase().includes(input.toLowerCase())
              }
              className="flex-1"
              style={{ minWidth: 0 }}
            />
            <Select
              value={grantMode}
              onChange={setGrantMode}
              style={{ width: 90 }}
              options={[
                { label: "Read", value: "read" },
                { label: "Write", value: "write" },
              ]}
            />
            <Button
              type="primary"
              onClick={handleGrant}
              loading={granting}
            >
              Grant
            </Button>
          </div>

          <Divider className="!my-1" />

          {grantsLoading ? (
            <Spin />
          ) : grants.length === 0 ? (
            <Empty
              description="No grants yet"
              image={Empty.PRESENTED_IMAGE_SIMPLE}
            />
          ) : (
            <List
              dataSource={grants}
              size="small"
              renderItem={(g) => {
                const displayName = userMap.get(g.grantee_user_id);
                return (
                  <List.Item
                    actions={[
                      <Button
                        key="revoke"
                        type="text"
                        danger
                        size="small"
                        onClick={() => handleRevoke(g)}
                      >
                        Revoke
                      </Button>,
                    ]}
                  >
                    <Space>
                      <Tag color={g.mode === "write" ? "orange" : "green"}>
                        {g.mode}
                      </Tag>
                      <Tooltip title={g.grantee_user_id}>
                        <Text>
                          {displayName
                            ? `${displayName} (${g.grantee_user_id.slice(0, 8)}…)`
                            : g.grantee_user_id}
                        </Text>
                      </Tooltip>
                    </Space>
                  </List.Item>
                );
              }}
            />
          )}
        </Space>
      </Modal>

      {/* ── Preview modal ── */}
      <Modal
        title={`Preview: ${previewName}`}
        open={previewOpen}
        onCancel={() => {
          setPreviewOpen(false);
          // Revoke any blob URL we created
          if (previewMime.startsWith("image/") && previewContent.startsWith("blob:")) {
            URL.revokeObjectURL(previewContent);
          }
        }}
        footer={null}
        width={700}
      >
        {previewLoading ? (
          <div className="flex justify-center p-8">
            <Spin />
          </div>
        ) : previewMime.startsWith("image/") ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img src={previewContent} alt={previewName} className="max-w-full" />
        ) : (
          <pre className="overflow-auto max-h-96 text-xs bg-gray-50 p-3 rounded">
            {previewContent || "(empty)"}
          </pre>
        )}
      </Modal>
    </App>
  );
}
