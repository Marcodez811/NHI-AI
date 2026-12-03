"use client";

import { useCallback } from "react";
import type { MutableRefObject } from "react";
import {
    classifyChatAttachment,
    linkChatDocuments,
    linkChatFiles,
    unlinkChatDocument,
    unlinkChatFile,
    uploadChatAttachment,
} from "../api/chat";
import type { ChatAttachment } from "../api/chat";
import type { ChatLimits } from "../api/config";
import type { ChatRuntime, ChatRuntimeStore, ComposerAttachment } from "./chatRuntimeStore";
import { errorText } from "./chatTurnRunner";
import { useClientConfig } from "./useClientConfig";

let localIdSeq = 0;
export function newLocalId(prefix: string): string {
    return globalThis.crypto?.randomUUID?.() ?? `${prefix}-${Date.now()}-${++localIdSeq}`;
}

/** Client-side echo of the server's own validation, for instant feedback before upload. */
function validateFile(file: File, limits: ChatLimits): string | null {
    const kind = classifyChatAttachment(file);
    if (!kind) return "不支援的檔案類型，僅接受 PDF、DOCX、TXT、MD 或 PNG、JPEG、WEBP 圖片。";
    const isPdf = file.name.toLowerCase().endsWith(".pdf");
    const limit = kind === "image" ? limits.max_image_bytes : isPdf ? limits.max_pdf_bytes : limits.max_document_bytes;
    if (file.size > limit) {
        const limitMb = Math.round(limit / (1024 * 1024));
        return `檔案超過大小上限（${limitMb} MB）。`;
    }
    return null;
}

/** Maps one composer attachment, e.g. when its upload settles. */
function mapAttachment(localId: string, change: Partial<ComposerAttachment>) {
    return (runtime: ChatRuntime) => ({
        attachments: runtime.attachments.map((item) => (item.localId === localId ? { ...item, ...change } : item)),
    });
}

type AttachmentDeps = {
    store: ChatRuntimeStore;
    keyRef: MutableRefObject<string>;
    activeSessionId: MutableRefObject<string | null>;
    resolveSession: (key: string) => Promise<string>;
    refreshQaFor: (id: string) => void;
};

/** The composer's attachment actions, acting on the visible conversation's runtime. */
export function useChatAttachments({ store, keyRef, activeSessionId, resolveSession, refreshQaFor }: AttachmentDeps) {
    const chatLimits = useClientConfig().chat;
    /** Uploads land in the runtime of the session they were started for, even after a switch. */
    const uploadOne = useCallback((targetId: string, file: File, localId: string): Promise<ChatAttachment | null> => {
        return uploadChatAttachment(targetId, file)
            .then((attachment) => {
                store.update(targetId, mapAttachment(localId, {
                    status: attachment.status, attachment, error: attachment.error ?? undefined,
                }));
                return attachment.status === "ready" ? attachment : null;
            })
            .catch((caught) => {
                store.update(targetId, mapAttachment(localId, { status: "failed", error: errorText(caught) }));
                return null;
            });
    }, [store]);

    /** Uploads files; resolves with the attachments that finished successfully. */
    const attachFiles = useCallback(async (files: File[]): Promise<ChatAttachment[]> => {
        const key = keyRef.current;
        const room = chatLimits.max_attachments - store.get(key).attachments.length;
        const accepted = files.slice(0, Math.max(room, 0));
        if (!accepted.length) return [];

        const targetId = await resolveSession(key);
        const uploads: Promise<ChatAttachment | null>[] = [];
        for (const file of accepted) {
            const localId = newLocalId("attachment");
            const invalid = validateFile(file, chatLimits);
            const entry: ComposerAttachment = invalid
                ? { localId, file, status: "failed", error: invalid }
                : { localId, file, status: "uploading" };
            store.update(targetId, (current) => ({ attachments: [...current.attachments, entry] }));
            if (!invalid) uploads.push(uploadOne(targetId, file, localId));
        }
        const done = await Promise.all(uploads);
        refreshQaFor(targetId);
        return done.filter((item): item is ChatAttachment => item !== null);
    }, [chatLimits, refreshQaFor, resolveSession, store, uploadOne]);

    /** Links already-stored files or knowledge-base documents to this conversation. */
    const attachExisting = useCallback(async (
        source: "upload" | "knowledge_base",
        entries: Array<Pick<ChatAttachment, "id" | "display_name" | "mime_type" | "kind" | "size_bytes">>,
    ) => {
        const key = keyRef.current;
        const current = store.get(key).attachments;
        const known = new Set(current.map((item) => item.attachment?.id));
        const fresh = entries
            .filter((entry) => !known.has(entry.id))
            .slice(0, Math.max(chatLimits.max_attachments - current.length, 0));
        if (!fresh.length) return;
        const targetId = await resolveSession(key);
        const ids = fresh.map((entry) => entry.id);
        if (source === "knowledge_base") await linkChatDocuments(targetId, ids);
        else await linkChatFiles(targetId, ids);
        store.update(targetId, (runtime) => ({
            attachments: [
                ...runtime.attachments,
                ...fresh.map((entry) => ({
                    localId: newLocalId("attachment"),
                    status: "ready" as const,
                    attachment: {
                        ...entry,
                        status: "ready" as const,
                        error: null,
                        text_chars: null,
                        created_at: new Date().toISOString(),
                        source,
                    },
                })),
            ],
        }));
    }, [chatLimits, resolveSession, store]);

    const removeAttachment = useCallback((localId: string) => {
        const key = keyRef.current;
        const target = store.get(key).attachments.find((item) => item.localId === localId);
        if (target?.attachment && activeSessionId.current) {
            // Unlink only: the file stays in "my files", the document stays in the knowledge base.
            const unlink = target.attachment.source === "knowledge_base" ? unlinkChatDocument : unlinkChatFile;
            void unlink(activeSessionId.current, target.attachment.id).catch(() => undefined);
        }
        store.update(key, (runtime) => ({ attachments: runtime.attachments.filter((item) => item.localId !== localId) }));
    }, [store]);


    return { attachFiles, attachExisting, removeAttachment };
}
