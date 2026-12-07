// A crash inside one panel should not blank the whole workbench: render errors
// are caught here and the panel can be retried without losing history or
// settings (both live in App, above this boundary).

import { Component } from "react";
import type { ErrorInfo, ReactNode } from "react";

interface Props {
  label: string;
  children: ReactNode;
}

interface State {
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(`[CalcMaster Pro] ${this.props.label} crashed:`, error, info.componentStack);
  }

  render(): ReactNode {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className="panel-error" role="alert">
        <h2>{this.props.label} stopped responding</h2>
        <p className="small muted">
          An unexpected error interrupted this panel. Your history and settings are unchanged.
        </p>
        <pre className="panel-error-detail">{error.message}</pre>
        <button className="btn" type="button" onClick={() => this.setState({ error: null })}>
          Reload panel
        </button>
      </div>
    );
  }
}
