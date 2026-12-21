import {
  BarChart3,
  Database,
  Info,
  MonitorCog,
  RadioTower,
  Share2,
  SlidersHorizontal,
  Volume2, // Othex
  ImageIcon, // Othex
  Telescope, // Othex 1.1.7
  type LucideIcon,
} from 'lucide-react';

export type SettingsSection =
  | 'radio'
  | 'sounds' // Othex
  | 'images' // Othex
  | 'analyzer' // Othex 1.1.7
  | 'local'
  | 'radio-app'
  | 'database'
  | 'fanout'
  | 'statistics'
  | 'about';

export const SETTINGS_SECTION_ORDER: SettingsSection[] = [
  'radio',
  'sounds', // Othex
  'images', // Othex
  'analyzer', // Othex 1.1.7
  'local',
  'fanout',
  'radio-app',
  'database',
  'statistics',
  'about',
];

export const SETTINGS_SECTION_LABELS: Record<SettingsSection, string> = {
  radio: 'Radio',
  sounds: 'Sounds and alerts', // Othex
  images: 'Images (meshpic)', // Othex
  analyzer: 'Mesh analyzer', // Othex 1.1.7
  local: 'Local Configuration',
  'radio-app': 'Radio-App Management',
  database: 'Database',
  fanout: 'MQTT & Automation',
  statistics: 'Statistics',
  about: 'About',
};

export const SETTINGS_SECTION_ICONS: Record<SettingsSection, LucideIcon> = {
  radio: RadioTower,
  sounds: Volume2, // Othex
  images: ImageIcon, // Othex
  analyzer: Telescope, // Othex 1.1.7
  local: MonitorCog,
  'radio-app': SlidersHorizontal,
  database: Database,
  fanout: Share2,
  statistics: BarChart3,
  about: Info,
};
