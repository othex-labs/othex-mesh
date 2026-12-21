import type { HealthStatus } from '../../types';
import { OTHEX_VERSION } from '../../othex/version';

const GITHUB_URL = 'https://github.com/othex-labs/othex-mesh';

function CreditLink({ href, children }: { href: string; children: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-flex min-h-[44px] items-center text-primary hover:underline"
    >
      {children}
    </a>
  );
}

/** Othex: About shows Othex Mesh; every project it brings together is on the Credits page. */
export function SettingsAboutSection({
  health,
  className,
}: {
  health?: HealthStatus | null;
  className?: string;
}) {
  const commit = health?.app_info?.commit_hash;

  return (
    <div className={className}>
      <div className="space-y-6">
        <div className="text-center space-y-1">
          <h3 className="text-lg font-medium">Othex Mesh {OTHEX_VERSION}</h3>
          {commit ? (
            <div className="text-sm text-muted-foreground">
              Build{' '}
              <span className="font-mono text-xs" title={commit}>
                {commit}
              </span>
            </div>
          ) : null}
        </div>

        <div className="space-y-2 rounded-[12px] bg-card p-4 text-center text-sm">
          <p className="text-foreground">
            Many open-source projects, brought together into one tool.
          </p>
          <p className="text-muted-foreground">Brought to the mesh community by ⚡️Zany</p>
          <p className="text-muted-foreground">
            Made by <CreditLink href="https://othexcorp.com">Othex Corp</CreditLink>
          </p>
          <p className="flex flex-wrap items-center justify-center gap-x-4 text-muted-foreground">
            <a
              href="#othex/credits"
              className="inline-flex min-h-[44px] items-center text-primary hover:underline"
            >
              Credits
            </a>
            <CreditLink href={`${GITHUB_URL}/blob/main/LICENSE.md`}>MIT License</CreditLink>
            <CreditLink href={GITHUB_URL}>Othex Mesh on GitHub</CreditLink>
          </p>
        </div>

        <div className="text-center">
          <a
            href="./api/debug"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-h-[44px] items-center text-xs text-muted-foreground hover:text-primary hover:underline"
          >
            Open debug support snapshot
          </a>
        </div>
      </div>
    </div>
  );
}
