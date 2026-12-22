import { useState, useCallback, useEffect, useRef } from 'react';
import { api } from '../api';
import { takePrefetchOrFetch } from '../prefetch';
import { toast } from '../components/ui/sonner';
import { hasManyRadios, refreshRadiosAfterChange } from '../othex/radioChoice';
import type {
  HealthStatus,
  RadioAdvertMode,
  RadioConfig,
  RadioConfigUpdate,
  RadioDiscoveryResponse,
  RadioDiscoveryTarget,
  RadioRegionDiscoveryResponse,
} from '../types';

export function useRadioControl() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [config, setConfig] = useState<RadioConfig | null>(null);
  // Othex: why `config` may be old: the last try to read it failed
  const [configError, setConfigError] = useState<string | null>(null);
  const [meshDiscovery, setMeshDiscovery] = useState<RadioDiscoveryResponse | null>(null);
  const [meshDiscoveryLoadingTarget, setMeshDiscoveryLoadingTarget] =
    useState<RadioDiscoveryTarget | null>(null);
  const [regionDiscovery, setRegionDiscovery] = useState<RadioRegionDiscoveryResponse | null>(null);
  const [regionDiscoveryLoading, setRegionDiscoveryLoading] = useState(false);

  const prevHealthRef = useRef<HealthStatus | null>(null);
  const rebootPollTokenRef = useRef(0);
  // Othex: a slow older answer must not replace what a newer read found
  const configReadRef = useRef(0);

  // Cancel any in-flight reboot polling on unmount
  useEffect(() => {
    return () => {
      rebootPollTokenRef.current += 1;
    };
  }, []);

  const fetchConfig = useCallback(async () => {
    const read = ++configReadRef.current;
    try {
      const data = await takePrefetchOrFetch('config', api.getRadioConfig);
      if (read !== configReadRef.current) return;
      setConfig(data);
      setConfigError(null);
    } catch (err) {
      if (read !== configReadRef.current) return;
      console.error('Failed to fetch config:', err);
      setConfigError(err instanceof Error ? err.message : 'The radio settings were not read.');
    }
  }, []);

  const handleSaveConfig = useCallback(
    async (update: RadioConfigUpdate, device?: string) => {
      try {
        await api.updateRadioConfig(update, device);
      } finally {
        // Othex: the message box counts the radio's name, which it has from the list
        if (update.name !== undefined && hasManyRadios()) void refreshRadiosAfterChange();
        await fetchConfig(); // also after a refused save: show what the radio holds now
      }
    },
    [fetchConfig]
  );

  const handleSetPrivateKey = useCallback(
    async (key: string, device?: string) => {
      try {
        await api.setPrivateKey(key, device);
      } finally {
        // Othex: also after an error, as the radio may have taken the key
        if (hasManyRadios()) void refreshRadiosAfterChange();
        await fetchConfig();
      }
    },
    [fetchConfig]
  );

  const handleReboot = useCallback(
    async (device?: string) => {
      await api.rebootRadio(device);
      setHealth((prev) =>
        prev ? { ...prev, radio_connected: false, radio_initializing: false } : prev
      );
      const pollToken = ++rebootPollTokenRef.current;
      const pollUntilReconnected = async () => {
        for (let i = 0; i < 30; i++) {
          await new Promise((r) => setTimeout(r, 1000));
          if (rebootPollTokenRef.current !== pollToken) return;
          try {
            const data = await api.getHealth();
            if (rebootPollTokenRef.current !== pollToken) return;
            setHealth(data);
            if (data.radio_connected) {
              fetchConfig();
              return;
            }
          } catch {
            // Keep polling
          }
        }
      };
      pollUntilReconnected();
    },
    [fetchConfig]
  );

  const handleDisconnect = useCallback(async () => {
    await api.disconnectRadio();
    const pausedHealth = await api.getHealth();
    setHealth(pausedHealth);
  }, []);

  const handleReconnect = useCallback(async () => {
    await api.reconnectRadio();
    const refreshedHealth = await api.getHealth();
    setHealth(refreshedHealth);
    if (refreshedHealth.radio_connected) {
      await fetchConfig();
    }
  }, [fetchConfig]);

  const handleAdvertise = useCallback(async (mode: RadioAdvertMode = 'flood') => {
    try {
      await api.sendAdvertisement(mode);
      toast.success(mode === 'zero_hop' ? 'Zero-hop advertisement sent' : 'Advertisement sent');
    } catch (err) {
      const label = mode === 'zero_hop' ? 'zero-hop advertisement' : 'advertisement';
      console.error(`Failed to send ${label}:`, err);
      toast.error(`Failed to send ${label}`, {
        description: err instanceof Error ? err.message : 'Check radio connection',
      });
    }
  }, []);

  const handleDiscoverMesh = useCallback(async (target: RadioDiscoveryTarget) => {
    setMeshDiscoveryLoadingTarget(target);
    try {
      const data = await api.discoverMesh(target);
      setMeshDiscovery(data);
      toast.success(
        data.results.length === 0
          ? 'No nearby nodes responded'
          : `Found ${data.results.length} nearby node${data.results.length === 1 ? '' : 's'}`
      );
    } catch (err) {
      console.error('Failed to discover nearby nodes:', err);
      toast.error('Failed to run mesh discovery', {
        description: err instanceof Error ? err.message : 'Check radio connection',
      });
    } finally {
      setMeshDiscoveryLoadingTarget(null);
    }
  }, []);

  const handleDiscoverRegions = useCallback(async (publicKeys?: string[]) => {
    setRegionDiscoveryLoading(true);
    try {
      const data = await api.discoverRegions(publicKeys);
      setRegionDiscovery(data);
      if (data.repeaters_queried === 0) {
        toast.info('No repeaters available to query for regions');
      } else if (data.regions.length === 0) {
        toast.info(
          `No regions reported (${data.repeaters_answered}/${data.repeaters_queried} repeaters answered)`
        );
      } else {
        toast.success(
          `Found ${data.regions.length} region${data.regions.length === 1 ? '' : 's'} from ${data.repeaters_answered}/${data.repeaters_queried} repeaters`
        );
      }
    } catch (err) {
      console.error('Failed to discover regions:', err);
      toast.error('Failed to discover regions', {
        description: err instanceof Error ? err.message : 'Check radio connection',
      });
    } finally {
      setRegionDiscoveryLoading(false);
    }
  }, []);

  const handleHealthRefresh = useCallback(async () => {
    try {
      const data = await api.getHealth();
      setHealth(data);
    } catch (err) {
      console.error('Failed to refresh health:', err);
    }
  }, []);

  return {
    health,
    setHealth,
    config,
    setConfig,
    prevHealthRef,
    configError,
    fetchConfig,
    handleSaveConfig,
    handleSetPrivateKey,
    handleReboot,
    handleDisconnect,
    handleReconnect,
    handleAdvertise,
    meshDiscovery,
    meshDiscoveryLoadingTarget,
    handleDiscoverMesh,
    regionDiscovery,
    regionDiscoveryLoading,
    handleDiscoverRegions,
    handleHealthRefresh,
  };
}
