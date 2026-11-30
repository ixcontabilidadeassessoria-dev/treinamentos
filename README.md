# Portal de Treinamentos

Plataforma de cursos para clientes e colaboradores do escritório.

## O que já funciona (versão 1)

- Login por e-mail e senha. Na primeira execução, a tela **/configurar** cria o administrador.
- **Perfis:** Administrador, Colaborador e Cliente. Cada curso define seu público (clientes, colaboradores ou todos).
- **Cursos → módulos → aulas.** Cada aula pode ter um vídeo (YouTube não listado, Vimeo ou Panda Video), um texto e um link de material de apoio.
- **Cadastro de alunos** individual ou em lote (colando do Excel). A senha é gerada automaticamente e vem com uma mensagem pronta para mandar no WhatsApp.
- **Progresso:** aulas concluídas e % do curso.
- **Tempo de estudo:** a página da aula soma o tempo a cada 15 s enquanto a aba está visível. Várias abas abertas não multiplicam o tempo.
- **Relatórios:** tempo por pessoa e período, progresso por curso (quem concluiu, quem está em andamento, quem não começou) e exportação para Excel (CSV).

## Próxima etapa (versão 2)

- Provas com banco de questões, sorteio de perguntas e alternativas embaralhadas, nota mínima e limite de tentativas.
- Certificado em PDF com código de validação público.

## Rodar no computador

```powershell
py -m pip install --user -r requirements.txt
py app.py
```

Depois abra http://localhost:5000.

### Dados de demonstração (só no computador local)

O banco local (`instance/plataforma.db`) já vem com dados de teste:

- Admin: `admin@demo.test` / `demo12345`
- Cliente: `maria@demo.test` / `demo12345`

Para começar do zero, apague `instance/plataforma.db`. Ao abrir o sistema de novo, aparece a tela de primeiro acesso.

## Colocar no ar (Render)

1. Suba esta pasta para um repositório no GitHub (privado).
2. No render.com, escolha **New → Blueprint** e selecione o repositório. O `render.yaml` cria o site e o banco PostgreSQL.
3. Abra o endereço gerado e crie o administrador em `/configurar`.
4. Para usar um domínio próprio (ex.: `cursos.seuescritorio.com.br`), adicione-o em **Settings → Custom Domains** e crie o registro CNAME no seu provedor de domínio.

Custo aproximado: web Starter (US$ 7/mês) + PostgreSQL básico (cerca de US$ 6/mês).

## Configuração (variáveis de ambiente)

| Variável | Para quê |
|---|---|
| `APP_NAME` | Nome exibido no topo e no login |
| `BRAND_COLOR` | Cor principal (hex) |
| `SECRET_KEY` | Chave de sessão (obrigatória em produção) |
| `DATABASE_URL` | PostgreSQL em produção. Vazio = SQLite local |
| `HTTPS` | `1` em produção |
