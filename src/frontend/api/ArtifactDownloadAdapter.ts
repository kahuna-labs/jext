import type { AcceptedDeliveryReportSelectionBrowserValue } from "../models/browserProjections";
import type {
  AuditCsvArtifactTransportResponse,
  AuditFilterTransportQuery,
  DeliveryReportArtifactTransportResponse,
} from "./reportingSchemas";

type AuditOrigin = Readonly<{
  actorId: string;
  workspaceId: string;
  filters: AuditFilterTransportQuery;
}>;

type OriginGuard<T> = (origin: T) => boolean;

type ArtifactMetadata = Readonly<{
  contentType: string;
  filename: string;
}>;

type ParsedHeader = Readonly<{
  value: string;
  parameters: ReadonlyMap<string, string>;
}>;

const reportArtifact: DeliveryReportArtifactTransportResponse = {
  contentType: "application/json",
  filename: "delivery-report.json",
};

const auditArtifact: AuditCsvArtifactTransportResponse = {
  contentType: "text/csv; charset=utf-8",
  filename: "audit-events.csv",
};

const tokenPattern = /^[!#$%&'*+\-.^_`|~0-9A-Za-z]+/;

function parseParameterizedHeader(raw: string | null): ParsedHeader {
  if (raw === null) {
    throw new Error("A required artifact response header is missing.");
  }

  const separator = raw.indexOf(";");
  const value = (separator === -1 ? raw : raw.slice(0, separator)).trim();
  const parameters = new Map<string, string>();
  let position = separator === -1 ? raw.length : separator;

  while (position < raw.length) {
    if (raw[position] !== ";") {
      throw new Error("Invalid artifact response header.");
    }
    position += 1;

    while (raw[position] === " " || raw[position] === "\t") position += 1;
    const nameMatch = tokenPattern.exec(raw.slice(position));
    if (nameMatch === null) {
      throw new Error("Invalid artifact response header parameter.");
    }
    const name = nameMatch[0].toLowerCase();
    position += nameMatch[0].length;

    while (raw[position] === " " || raw[position] === "\t") position += 1;
    if (raw[position] !== "=") {
      throw new Error("Invalid artifact response header parameter.");
    }
    position += 1;
    while (raw[position] === " " || raw[position] === "\t") position += 1;

    let parameterValue = "";
    if (raw[position] === '"') {
      position += 1;
      let closed = false;
      while (position < raw.length) {
        const character = raw[position];
        position += 1;
        if (character === '"') {
          closed = true;
          break;
        }
        if (character === "\\") {
          if (position >= raw.length) {
            throw new Error("Invalid quoted artifact header parameter.");
          }
          const escaped = raw[position];
          if (escaped === "\r" || escaped === "\n") {
            throw new Error("Invalid quoted artifact header parameter.");
          }
          parameterValue += escaped;
          position += 1;
        } else {
          if (character === "\r" || character === "\n") {
            throw new Error("Invalid quoted artifact header parameter.");
          }
          parameterValue += character;
        }
      }
      if (!closed) {
        throw new Error("Invalid quoted artifact header parameter.");
      }
    } else {
      const valueMatch = tokenPattern.exec(raw.slice(position));
      if (valueMatch === null) {
        throw new Error("Invalid artifact response header parameter value.");
      }
      parameterValue = valueMatch[0];
      position += valueMatch[0].length;
    }

    while (raw[position] === " " || raw[position] === "\t") position += 1;
    if (position < raw.length && raw[position] !== ";") {
      throw new Error("Invalid artifact response header.");
    }
    if (parameters.has(name)) {
      throw new Error("Duplicate artifact response header parameter.");
    }
    parameters.set(name, parameterValue);
  }

  return { value, parameters };
}

function validateArtifactResponse(
  response: Response,
  expected: ArtifactMetadata,
): void {
  if (
    !response.ok ||
    response.status === 204 ||
    response.status === 205 ||
    response.status === 206 ||
    response.body === null
  ) {
    throw new Error("The response is not a complete successful artifact.");
  }

  const contentType = parseParameterizedHeader(
    response.headers.get("Content-Type"),
  );
  const expectedMediaType = expected.contentType.split(";")[0].trim();
  if (contentType.value.toLowerCase() !== expectedMediaType.toLowerCase()) {
    throw new Error("The artifact content type does not match.");
  }
  if (
    expected.contentType === "text/csv; charset=utf-8" &&
    contentType.parameters.get("charset")?.toLowerCase() !== "utf-8"
  ) {
    throw new Error("The audit artifact must use UTF-8.");
  }

  const disposition = parseParameterizedHeader(
    response.headers.get("Content-Disposition"),
  );
  if (disposition.value.toLowerCase() !== "attachment") {
    throw new Error("The artifact response is not an attachment.");
  }

  const filename = disposition.parameters.get("filename");
  const extendedFilename = disposition.parameters.get("filename*");
  if (filename === undefined && extendedFilename === undefined) {
    throw new Error("The artifact attachment filename is missing.");
  }
  if (filename !== undefined && filename !== expected.filename) {
    throw new Error("The artifact attachment filename does not match.");
  }
  if (extendedFilename !== undefined) {
    const firstQuote = extendedFilename.indexOf("'");
    const secondQuote = extendedFilename.indexOf("'", firstQuote + 1);
    if (
      firstQuote <= 0 ||
      secondQuote === -1 ||
      extendedFilename.slice(0, firstQuote).toLowerCase() !== "utf-8"
    ) {
      throw new Error("The extended artifact filename is invalid.");
    }
    const decodedFilename = decodeURIComponent(
      extendedFilename.slice(secondQuote + 1),
    );
    if (decodedFilename !== expected.filename) {
      throw new Error("The artifact attachment filename does not match.");
    }
  }
}

function requireCurrent<T>(guard: OriginGuard<T>, origin: T): void {
  if (!guard(origin)) {
    throw new Error("The artifact's originating selection is obsolete.");
  }
}

async function presentArtifact<T>(
  response: Response,
  origin: T,
  isCurrent: OriginGuard<T> | undefined,
  expected: ArtifactMetadata,
): Promise<void> {
  if (isCurrent === undefined) {
    throw new Error("An originating selection guard is required.");
  }

  const currentGuard = isCurrent;
  const snapshot = structuredClone(origin);
  requireCurrent(currentGuard, snapshot);

  validateArtifactResponse(response, expected);
  const blob = await response.blob();
  requireCurrent(currentGuard, snapshot);

  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = expected.filename;
  anchor.hidden = true;

  try {
    document.body.appendChild(anchor);
    anchor.click();
  } finally {
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

export class ArtifactDownloadAdapter {
  present(
    response: Response,
    origin: AcceptedDeliveryReportSelectionBrowserValue,
    isCurrent?: () => boolean,
  ): Promise<void>;
  present(
    response: Response,
    origin: AuditOrigin,
    isCurrent?: () => boolean,
  ): Promise<void>;
  present(
    response: Response,
    origin: AcceptedDeliveryReportSelectionBrowserValue | AuditOrigin,
    isCurrent?: () => boolean,
  ): Promise<void> {
    if ("filters" in origin) {
      return this.presentAudit(response, origin, isCurrent);
    }
    return this.presentReport(response, origin, isCurrent);
  }

  // 
  presentReport(
    response: Response,
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    isCurrent?: OriginGuard<AcceptedDeliveryReportSelectionBrowserValue>,
  ): Promise<void> {
    return presentArtifact(response, selection, isCurrent, reportArtifact);
  }

  // 
  presentAudit(
    response: Response,
    origin: AuditOrigin,
    isCurrent?: OriginGuard<AuditOrigin>,
  ): Promise<void> {
    return presentArtifact(response, origin, isCurrent, auditArtifact);
  }

  download(
    response: Response,
    selection: AcceptedDeliveryReportSelectionBrowserValue,
    isCurrent?: OriginGuard<AcceptedDeliveryReportSelectionBrowserValue>,
  ): Promise<void> {
    return this.presentReport(response, selection, isCurrent);
  }
}

// 
