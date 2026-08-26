import React from 'react';
import { render } from '@testing-library/react';

jest.mock('react-router-dom', () => ({
  BrowserRouter: ({ children }) => <div>{children}</div>,
  Routes: ({ children }) => <div>{children}</div>,
  Route: ({ element }) => <div>{element}</div>,
  Navigate: () => <div>Redirect</div>,
  useNavigate: () => jest.fn(),
  useLocation: () => ({ pathname: '/' }),
  useParams: () => ({}),
  Link: ({ children, to }) => <a href={to}>{children}</a>,
}));

import App from './App';

test('renders App without crashing', () => {
  const { container } = render(<App />);
  expect(container).toBeDefined();
});
