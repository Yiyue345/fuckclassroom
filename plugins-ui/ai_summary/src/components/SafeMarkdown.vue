<script setup lang="ts">
import { computed } from 'vue'
import { parseMarkdownBlocks, type InlineToken } from '../utils/markdown'

const props = defineProps<{
  source: string
}>()

const blocks = computed(() => parseMarkdownBlocks(props.source))

function tokenKey(token: InlineToken, idx: number): string {
  return `${token.kind}-${idx}`
}
</script>

<template>
  <article class="md-prose">
    <template v-for="(block, bIdx) in blocks" :key="bIdx">
      <h1 v-if="block.kind === 'heading' && block.level === 1" class="md-h1">
        <template v-for="(token, tIdx) in block.tokens" :key="tokenKey(token, tIdx)">
          <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
          <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
          <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
          <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
          <template v-else>{{ token.text }}</template>
        </template>
      </h1>

      <h2 v-else-if="block.kind === 'heading' && block.level === 2" class="md-h2">
        <template v-for="(token, tIdx) in block.tokens" :key="tokenKey(token, tIdx)">
          <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
          <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
          <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
          <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
          <template v-else>{{ token.text }}</template>
        </template>
      </h2>

      <h3 v-else-if="block.kind === 'heading' && block.level === 3" class="md-h3">
        <template v-for="(token, tIdx) in block.tokens" :key="tokenKey(token, tIdx)">
          <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
          <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
          <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
          <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
          <template v-else>{{ token.text }}</template>
        </template>
      </h3>

      <h4 v-else-if="block.kind === 'heading'" class="md-h4">
        <template v-for="(token, tIdx) in block.tokens" :key="tokenKey(token, tIdx)">
          <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
          <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
          <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
          <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
          <template v-else>{{ token.text }}</template>
        </template>
      </h4>

      <p v-else-if="block.kind === 'paragraph'" class="md-p">
        <template v-for="(token, tIdx) in block.tokens" :key="tokenKey(token, tIdx)">
          <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
          <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
          <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
          <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
          <template v-else>{{ token.text }}</template>
        </template>
      </p>

      <ol v-else-if="block.kind === 'list' && block.ordered" class="md-list md-list--ordered">
        <li v-for="(item, iIdx) in block.items" :key="iIdx" class="md-list-item">
          <template v-for="(token, tIdx) in item" :key="tokenKey(token, tIdx)">
            <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
            <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
            <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
            <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
            <template v-else>{{ token.text }}</template>
          </template>
        </li>
      </ol>

      <ul v-else-if="block.kind === 'list'" class="md-list">
        <li v-for="(item, iIdx) in block.items" :key="iIdx" class="md-list-item">
          <template v-for="(token, tIdx) in item" :key="tokenKey(token, tIdx)">
            <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
            <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
            <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
            <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
            <template v-else>{{ token.text }}</template>
          </template>
        </li>
      </ul>

      <blockquote v-else-if="block.kind === 'blockquote'" class="md-quote">
        <p v-for="(line, lIdx) in block.lines" :key="lIdx" class="md-quote-line">
          <template v-for="(token, tIdx) in line" :key="tokenKey(token, tIdx)">
            <code v-if="token.kind === 'code'" class="md-inline-code">{{ token.text }}</code>
            <strong v-else-if="token.kind === 'strong'">{{ token.text }}</strong>
            <em v-else-if="token.kind === 'em'">{{ token.text }}</em>
            <del v-else-if="token.kind === 'del'">{{ token.text }}</del>
            <template v-else>{{ token.text }}</template>
          </template>
        </p>
      </blockquote>

      <div v-else-if="block.kind === 'code'" class="md-code-block">
        <div v-if="block.language" class="md-code-lang">{{ block.language }}</div>
        <pre class="md-pre"><code>{{ block.content }}</code></pre>
      </div>

      <hr v-else-if="block.kind === 'hr'" class="md-hr" />
    </template>
  </article>
</template>
