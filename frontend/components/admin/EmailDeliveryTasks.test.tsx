import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchWithAuth } from '@/lib/auth';
import { EmailDeliveryTasks } from './EmailDeliveryTasks';

vi.mock('@/lib/auth', () => ({ fetchWithAuth: vi.fn() }));
const task = { id: 10, conversation_id: 7, subject: 'Proposta MP-0001-2026', client: 'Cliente Teste', created_at: '2026-11-29T10:00:00Z', reference: null,
  issue: { kind: 'failed', recipient: 'client@example.com', status_code: '5.1.1', reason: 'Endereço inexistente ou inválido.', matched: true } };
beforeEach(() => { vi.clearAllMocks(); });

describe('Email delivery tasks', () => {
  it('shows actionable failure details and opens the corresponding email', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue({ count: 1, next: null, results: [task] });
    render(<EmailDeliveryTasks />);
    expect(await screen.findByText('Cliente Teste')).toBeInTheDocument();
    expect(screen.getByText('Endereço inexistente ou inválido.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Abrir email' })).toHaveAttribute('href', '/admin/apoio?conversa=7&canal=email');
    expect(screen.getByRole('button', { name: 'Seguinte' })).toBeDisabled();
  });

  it('records an address correction explicitly without sending an email', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValueOnce({ count: 1, next: null, results: [task] })
      .mockResolvedValueOnce({ detail: 'Seguimento registado.' })
      .mockResolvedValue({ count: 0, next: null, results: [] });
    const changed = vi.fn();
    render(<EmailDeliveryTasks onChanged={changed} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Tratar falha de entrega' }));
    fireEvent.change(screen.getByLabelText('Ação realizada'), { target: { value: 'corrected_address' } });
    fireEvent.change(screen.getByLabelText('Endereço correto'), { target: { value: 'corrected@example.com' } });
    fireEvent.change(screen.getByLabelText('Resultado e próximo passo'), { target: { value: 'Confirmado por telefone.' } });
    fireEvent.click(screen.getByRole('button', { name: 'Registar seguimento' }));
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    const call = vi.mocked(fetchWithAuth).mock.calls.find(([, options]) => options?.method === 'POST');
    expect(call?.[0]).toBe('/api/support-conversations/7/email-delivery-resolve/');
    expect(JSON.parse(String(call?.[1]?.body))).toMatchObject({ report_id: 10, outcome: 'corrected_address', address: 'corrected@example.com' });
    expect(fetchWithAuth).not.toHaveBeenCalledWith(expect.stringContaining('email-send'), expect.anything());
    expect(await screen.findByText('Sem falhas de entrega por tratar.')).toBeInTheDocument();
  });

  it('does not offer address correction for an unmatched notice', async () => {
    vi.mocked(fetchWithAuth).mockResolvedValue({ count: 1, next: null, results: [{ ...task, issue: { ...task.issue, matched: false } }] });
    render(<EmailDeliveryTasks />);
    fireEvent.click(await screen.findByRole('button', { name: 'Tratar falha de entrega' }));
    expect(screen.queryByRole('option', { name: 'Corrigir endereço deste atendimento' })).not.toBeInTheDocument();
    expect(screen.getByText(/Envio original não identificado/)).toBeInTheDocument();
  });

  it('shows an error rather than hiding unavailable tasks as zero', async () => {
    vi.mocked(fetchWithAuth).mockRejectedValue(new Error('Unavailable'));
    render(<EmailDeliveryTasks />);
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText('Sem falhas de entrega por tratar.')).not.toBeInTheDocument();
  });
});
