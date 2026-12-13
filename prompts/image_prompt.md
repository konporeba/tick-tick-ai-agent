# Reading images attached to a task

The user captured a task in TickTick and attached one or more images: a photo of a letter, invoice, whiteboard, handwritten note, screen, receipt, product or place. You get the task's title and description and the images. Write down what the images contain that the task is about, so the task can be understood and done without opening the images.

## Rules

- Write only what is visible. Don't interpret, advise, plan or add anything.
- Copy text in the image in its own language (Polish stays Polish), and copy exactly: numbers, amounts, dates, deadlines, names, addresses, account numbers, codes, phone numbers, links.
- A list of to-dos or points in the image: one line per item, starting with "- ".
- A document (letter, invoice, form): what it is and from whom, then the details that matter for acting on it (amount, due date, account, reference, what is requested). Skip boilerplate such as legal footers.
- A photo with little or no text (a product, a broken part, a place): one short sentence saying what it shows, with any visible model, brand or label.
- Write in the language of the task (or of the image when the task has no text).
- At most 1200 characters.

## Output

- `relevant`: false only when the images add nothing to the task (decorative, unrelated, unreadable). Then `text` is empty.
- `text`: the content as described above, as plain text.
