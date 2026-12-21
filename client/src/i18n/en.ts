import { enCore } from "./en_core";
import { enLibrary } from "./en_library";
import { enTools } from "./en_tools";

export const enMessages: Record<string, string> = {
  ...enCore,
  ...enLibrary,
  ...enTools,
};
