# Como alterar produtos e preços 🍔

Há duas maneiras. A primeira é a mais fácil e não precisa de computador.

## Maneira 1 — Pelo próprio Telegram (só o gestor)

Estes comandos só funcionam para quem estiver em `ADMIN_CHAT_IDS`.
Envia-os na conversa com o bot:

| O que queres | Comando | Exemplo |
|---|---|---|
| Ver produtos e ids | `/produtos_admin` | |
| Adicionar produto | `/novo_produto Nome \| preço \| Categoria \| Descrição` | `/novo_produto Hambúrguer Veggie \| 7,50 \| Hambúrgueres \| Grão-de-bico, alface e tomate` |
| Mudar um preço | `/preco ID NOVO_PRECO` | `/preco hamburguer-classico 9,00` |
| Esconder um produto | `/desativar ID` | `/desativar brownie` |
| Voltar a mostrar | `/ativar ID` | `/ativar brownie` |
| Apagar de vez | `/apagar_produto ID` | `/apagar_produto brownie` |

- O **ID** é o código do produto (sem espaços nem acentos). Vês todos com `/produtos_admin`.
- O preço pode levar vírgula: `7,50`.
- Categoria nova aparece sozinha no menu dos clientes.
- As alterações valem **imediatamente**, sem reiniciar nada.

## Maneira 2 — Editar o ficheiro `products.json`

É aqui que estão os itens e os preços. Cada produto é um bloco:

```json
{
  "id": "hamburguer-classico",
  "name": "Hambúrguer Clássico",
  "description": "Carne 150g, queijo, alface, tomate e molho da casa.",
  "price": 8.50,
  "category": "Hambúrgueres",
  "active": true
}
```

- `name` → nome que o cliente vê
- `description` → descrição que o cliente vê
- `price` → **preço** (com ponto: `8.50`, não `8,50`)
- `category` → categoria no menu
- `active` → `true` mostra, `false` esconde
- `id` → código único, sem espaços nem acentos; não mudes o de produtos existentes

Para **adicionar**, copia um bloco inteiro, cola depois de uma vírgula e altera
os valores. O erro mais comum é esquecer a **vírgula entre blocos**. Se o menu
ficar vazio, cola o ficheiro em https://jsonlint.com para ver onde está o erro.

> Se o bot estiver num servidor, o ficheiro fica em
> `/opt/telegram-bot-vendas/products.json` — mas nesse caso usa a Maneira 1,
> que é mais simples e não precisa de acesso ao servidor.
