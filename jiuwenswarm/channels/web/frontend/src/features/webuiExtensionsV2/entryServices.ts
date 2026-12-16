import type { NativeModelImportOptions, NativeModelImportResult, NativeWorkspaceConfiguration } from './extensionSdkTypes';
import type { NativeAuthRejection, NativeServiceFailure } from '../../services/nativeConnections';
import type { InstalledWebUIExtension } from './readInstalledExtensions';


/** Connections the entry submits through configureServices before the workspace is activated. */
export type EntryServiceConfiguration = { readonly accountId: string } | NativeWorkspaceConfiguration;


export interface PreparedEntryServices {
  readonly accountId: string;
  importModels(
    serviceId: string, signal: AbortSignal, options?: NativeModelImportOptions,
  ): Promise<NativeModelImportResult>;
  activate(): () => void;
  dispose(): void;
}

export type PrepareEntryServices = (
  extension: InstalledWebUIExtension, configuration: EntryServiceConfiguration, signal: AbortSignal,
  onFailed: (failure: NativeServiceFailure, signal: AbortSignal) => Promise<void>,
  onRejected: (rejection: NativeAuthRejection, signal: AbortSignal) => Promise<void>,
) => Promise<PreparedEntryServices>;
