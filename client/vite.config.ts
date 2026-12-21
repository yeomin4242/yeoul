import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";

const libraryModules = [
  "/src/MeetingLibrary.tsx",
  "/src/components/library/",
  "/src/NotesDocument.tsx",
  "/src/NotesRevision.tsx",
  "/src/NoteTemplates.tsx",
  "/src/AutoNotes.tsx",
  "/src/MeetingAudio.tsx",
  "/src/MeetingExport.tsx",
  "/src/MeetingQuestions.tsx",
  "/src/MeetingReview.tsx",
  "/src/CollectionQuestions.tsx",
  "/src/SavedQuestions.tsx",
  "/src/SelectiveMerge.tsx",
  "/src/TranscriptDeletion.tsx",
  "/src/TranscriptRetention.tsx",
  "/src/ArchiveBackup.tsx",
  "/src/ArchiveControls.tsx",
];

export default defineConfig({
  plugins: [react()],
  server: { port: 1420, strictPort: true },
  clearScreen: false,
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes("node_modules/react") || id.includes("node_modules/scheduler")) return "vendor-react";
          if (id.includes("node_modules/lucide-react")) return "vendor-icons";
          if (id.includes("/src/i18n/en")) return "i18n-en";
          if (libraryModules.some((segment) => id.includes(segment))) return "feature-library";
        },
      },
    },
  },
  test: { environment: "jsdom" },
});
